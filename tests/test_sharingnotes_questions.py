import asyncio
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from sonalore_app import homework
from sonalore_app.background_wakeup import library_changes
from sonalore_app.sharingnotes_mock_api import MockPublishAPI
from sonalore_app.sharingnotes_publish import AutoPublisher, PublishConfig, PublishError, PublishState, Publisher
from sonalore_app.sharingnotes_questions import publish_questions
from tests.test_homework import pdf, png, sha


class QuestionPublishingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.settings = SimpleNamespace(storage_root=self.folder / "library", categories=["光学"])
        self.api = MockPublishAPI()
        self.state = PublishState(self.folder / "state.json")
        self.publisher = Publisher(self.api, ["*"], self.state)

    def add(self, number, uploads=(), **more):
        files = {}
        for index, data in enumerate(uploads):
            path = self.folder / f"upload-{index}"
            path.write_bytes(data)
            files[sha(data)] = path, homework.file_type(data[:16])
        change = {"id": hashlib.md5(number.encode()).hexdigest(), "course": "光学", "chapter": "第1章", "number": number,
                  "statement": "题", "solution": "解", "publish": True, **more}
        if not change.get("delete"):
            change.setdefault("attachments", [])
        return homework.save(self.settings, [change], files)[0][0]

    def publish(self):
        return {result["bank"]: result for result in publish_questions(self.publisher, self.settings)}

    def assert_same(self, bank="homework-bank"):
        text, files = homework.published(self.settings, bank)
        self.assertEqual(self.api.banks[bank]["text"], text)
        online = self.api.banks[bank]["files"]
        for address, path in files.items():
            if not address.startswith("originals/"):
                self.assertEqual(online[address], path.read_bytes())

    def test_online_is_a_copy_of_the_library(self):
        self.assertEqual({result["status"] for result in self.publish().values()}, {"unchanged"}, "an empty library puts nothing online")
        self.assertIsNone(self.api.banks["homework-bank"]["text"])
        figure, original = png("图"), pdf(2)
        self.add("1.1", [figure], attachments=[{"sha256": sha(figure), "name": "图"}])
        self.add("一.1", [original], bank="past-papers", source={"sha256": sha(original), "name": "卷.pdf", "page": 1, "printedPage": 1})
        self.assertEqual({bank: (result["status"], result["questions"]) for bank, result in self.publish().items()},
                         {"homework-bank": ("accepted", 1), "past-papers": ("accepted", 1)})
        self.assert_same()
        self.assert_same("past-papers")
        self.assertIn(sha(original), self.api.stored, "the original can be downloaded")
        before = len(self.api.calls)
        self.assertEqual({result["status"] for result in self.publish().values()}, {"unchanged"})
        self.assertEqual(len(self.api.calls) - before, 2, "one look at each bank")

    def test_somebody_else_changed_what_is_online(self):
        first = self.add("1.1")
        self.publish()
        bank = self.api.banks["homework-bank"]
        bank["files"]["figures/" + "0" * 64 + ".png"] = b"left over"
        foreign = json.loads(bank["text"])
        foreign["questions"][0]["solution"] = "别处改的"
        bank["text"] = json.dumps(foreign).encode()
        self.assertEqual(self.publish()["homework-bank"]["status"], "accepted", "the library is the original")
        self.assert_same()
        foreign["questions"].append({**foreign["questions"][0], "id": "f" * 32, "number": "9.9"})
        bank["text"] = text = json.dumps(foreign).encode()
        result = self.publish()["homework-bank"]
        self.assertEqual(result["status"], "held")
        self.assertIn("第1章 9.9", result["error"])
        self.assertEqual(bank["text"], text, "nothing was taken down")
        self.assertEqual(first["revision"], 1)

    def test_only_what_was_deleted_or_made_private_goes_offline(self):
        self.add("1.1"), self.add("1.2"), self.add("1.3")
        self.publish()
        self.add("1.1", revision=1, delete=True)
        self.add("1.2", revision=1, publish=False)
        self.assertEqual(self.publish()["homework-bank"]["questions"], 1)
        self.assert_same()
        # The folder of a question is gone from the disk: nobody has asked for that.
        (self.settings.storage_root / "光学/.sonalore-homework" / hashlib.md5(b"1.3").hexdigest() / "question.json").unlink()
        self.assertEqual(self.publish()["homework-bank"]["status"], "held")

    def test_a_damaged_file_online_is_replaced_and_a_missing_one_here_is_told(self):
        figure = png("图")
        saved = self.add("1.1", [figure], attachments=[{"sha256": sha(figure), "name": "图"}])
        self.publish()
        self.api.banks["homework-bank"]["files"][f"figures/{sha(figure)}.png"] = b"broken"
        self.assertEqual(self.publish()["homework-bank"]["files"], 1)
        self.assert_same()
        (self.settings.storage_root / "光学/.sonalore-homework" / saved["id"] / saved["attachments"][0]["file"]).unlink()
        results = self.publish()
        self.assertEqual((results["homework-bank"]["status"], results["past-papers"]["status"]), ("error", "unchanged"))

    def test_an_older_site_and_a_lost_connection(self):
        self.add("1.1")
        handle = self.api._handle
        for code in (400, 404):
            self.api._handle = lambda *args: (code, {"status": "rejected"})
            self.assertEqual(self.publish()["homework-bank"]["status"], "unsupported")
        self.api._handle = handle
        self.api.drop_next_response = True
        self.assertEqual(self.publish()["homework-bank"]["status"], "retry")
        self.assertEqual(self.publish()["homework-bank"]["status"], "accepted")

    def test_a_broken_connection_costs_one_file(self):
        figure = png("图")
        self.add("1.1", [figure], attachments=[{"sha256": sha(figure), "name": "图"}])
        handle, broken = self.api._handle, []

        def shaky(method, path, *more):
            if "/files/" in path and len(broken) < 2:
                broken.append(path)
                raise PublishError("发布接口不可达：EOF")
            return handle(method, path, *more)
        self.api._handle = shaky
        self.assertEqual(self.publish()["homework-bank"]["status"], "accepted")
        self.assertEqual(len(broken), 2)
        self.assert_same()

    def test_a_saved_question_is_online_by_itself(self):
        async def scenario():
            store = SimpleNamespace(iter_records=lambda: [], find=lambda ident: None)
            auto = AutoPublisher(store, PublishConfig("https://notes.example", "t", ["*"]), transport=self.api,
                                 state=self.state, debounce=0, retry=0, questions=self.settings)

            async def online(numbers, busy=False):
                for _ in range(200):
                    await asyncio.sleep(0.01)
                    text = self.api.banks.get("homework-bank", {}).get("text")
                    if text and [row["number"] for row in json.loads(text)["questions"]] == numbers and auto.busy == busy:
                        return
                self.fail(f"not online: {numbers}, {auto.question_results}")
            await asyncio.to_thread(self.add, "1.1")
            self.assertTrue(await auto.start())
            try:
                await online(["1.1"])
                await library_changes.wait(library_changes.version, 0)  # as in the service: changes come from a worker thread
                self.api.drop_next_response = True
                await asyncio.to_thread(self.add, "1.2")
                await online(["1.1", "1.2"])
                self.assertEqual(auto.question_results["homework-bank"]["status"], "accepted")
                # A long run of notes does not hold them up.
                release = threading.Event()
                auto.run_once = lambda: release.wait(5) and []
                try:
                    library_changes.notify(None)
                    await asyncio.sleep(0.02)
                    self.assertTrue(auto.running)
                    await asyncio.to_thread(self.add, "1.3")
                    await online(["1.1", "1.2", "1.3"], busy=True)
                finally:
                    release.set()
            finally:
                await auto.close()
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
