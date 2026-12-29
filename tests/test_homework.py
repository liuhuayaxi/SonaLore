import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sonalore_app import homework
from sonalore_app.homework import homework_router
from sonalore_app.course_file_routes import CourseFileAPI


class HomeworkTests(unittest.TestCase):
    def test_image_first_upload_edit_and_conflict(self):
        with tempfile.TemporaryDirectory() as path:
            settings = SimpleNamespace(storage_root=Path(path), categories=["课程"])
            app = FastAPI()
            app.include_router(homework_router(settings, CourseFileAPI.guard, asyncio.Lock()))
            client = TestClient(app)
            form = dict(course="课程", chapter="第1章", number="1.1", question_id=uuid4().hex)
            self.assertEqual(client.post("/api/homework", data=form).status_code, 403)
            client.headers["X-SonaLore-Client"] = "course-files"
            self.assertEqual(client.post("/api/homework", data=form, files={"files":("x.svg", b"<svg/>")}).status_code, 422)
            saved = client.post("/api/homework", data=form, files={"files":("原题.pdf", b"%PDF-1.7\n")})
            self.assertEqual(saved.status_code, 200, saved.text)
            q = saved.json()
            asset = q["attachments"][0]["file"]
            url = f"/api/homework/{q['id']}/files/{asset}"
            self.assertEqual(client.get(url, params={"course":"课程"}).content, b"%PDF-1.7\n")
            self.assertEqual(client.post("/api/homework", data=form).status_code, 409)
            form.update(revision=1, publish=True)
            self.assertEqual(client.post("/api/homework", data=form).status_code, 422)
            form.update(statement="$x^2=4$", solution=r"$x=\pm2$")
            self.assertEqual(client.post("/api/homework", data=form).status_code, 200)
            listed = client.get("/api/homework").json()["questions"][0]["attachments"]
            self.assertEqual([{key: value for key, value in asset.items() if key != "sha256"} for asset in listed], q["attachments"])
            self.assertEqual(client.get("/api/homework", params={"category":"../"}).status_code, 422)

            # A prior checkout's homework stays visible and editable in place.
            course = Path(path) / "课程"
            (course / ".sonalore-homework").rename(course / ".qwenasr-homework")
            self.assertEqual(client.get(url, params={"course":"课程"}).content, b"%PDF-1.7\n")
            del client.headers["X-SonaLore-Client"]
            client.headers["X-QwenASR-Client"] = "course-files"
            form.update(revision=2, solution="$x=2$ or $x=-2$")
            self.assertEqual(client.post("/api/homework", data=form).status_code, 200)
            self.assertFalse((course / ".sonalore-homework").exists())


def png(text):
    return b"\x89PNG\r\n\x1a\n" + text.encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pdf(pages):
    import pymupdf
    with pymupdf.open() as document:
        for number in range(pages):
            document.new_page().insert_text((72, 72), f"page {number + 1}")
        return document.tobytes()


class LibraryTests(unittest.TestCase):
    """What scripts/questions.py and the publisher rely on."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = SimpleNamespace(storage_root=Path(folder.name), categories=["光学", "通信"])
        app = FastAPI()
        app.include_router(homework_router(self.settings, CourseFileAPI.guard, asyncio.Lock()))
        self.client = TestClient(app, headers={"X-SonaLore-Client": "course-files"})

    def batch(self, *questions, files=()):
        return self.client.post("/api/homework/batch", files=[("message", ("m.json", json.dumps({"questions": questions}).encode())),
                                                              *(("files", ("f", data)) for data in files)])

    def question(self, number, **more):
        return {"id": hashlib.md5(number.encode()).hexdigest(), "course": "光学", "chapter": "第10章", "number": number, "statement": "题 " + number,
                "solution": "解", "publish": True, "attachments": [], **more}

    def catalog(self, bank="homework-bank"):
        text, files = homework.published(self.settings, bank)
        return json.loads(text)["questions"], files

    def test_a_batch_is_saved_whole_or_not_at_all(self):
        good, bad = self.question("7.2"), self.question("7.10", solution=" ")
        answer = self.batch(good, bad, self.question("7.3", attachments=[{"sha256": sha(b"x"), "name": "图"}]))
        self.assertEqual(answer.status_code, 422)
        self.assertIn("7.10：发布前请填写题目和解析", answer.json()["detail"])
        self.assertIn("7.3：缺少附件 图", answer.json()["detail"])
        self.assertEqual(self.catalog()[0], [])

        figure, answer_figure = png("题图"), png("解答图")
        good["attachments"] = [{"sha256": sha(figure), "name": "题图.png"}, {"sha256": sha(answer_figure), "name": "解答图", "role": "solution"}]
        saved = self.batch(good, self.question("7.10"), files=[figure, answer_figure])
        self.assertEqual((saved.status_code, saved.json()["changed"]), (200, 2), saved.text)
        rows, files = self.catalog()
        self.assertEqual([row["number"] for row in rows], ["7.2", "7.10"])
        self.assertEqual([(a["name"], a["role"]) for a in rows[0]["attachments"]], [("题图", "statement"), ("解答图", "solution")])
        self.assertEqual({address: path.read_bytes() for address, path in files.items()},
                         {f"figures/{sha(figure)}.png": figure, f"figures/{sha(answer_figure)}.png": answer_figure})

        again = self.batch({**good, "revision": 1})
        self.assertEqual((again.status_code, again.json()["changed"]), (200, 0), "the same once more is no change")
        self.assertEqual(self.batch(good).status_code, 409, "somebody has saved it since")
        new = png("重画")
        changed = self.batch({**good, "revision": 1, "attachments": [{"sha256": sha(new), "name": "题图"}, good["attachments"][1]]}, files=[new])
        self.assertEqual(changed.json()["questions"][0]["revision"], 2, changed.text)
        self.assertEqual(set(self.catalog()[1]), {f"figures/{sha(new)}.png", f"figures/{sha(answer_figure)}.png"})
        self.assertEqual(len(list((self.settings.storage_root / "光学/.sonalore-homework" / good["id"]).glob("*.png"))), 2, "the old figure is gone")

    def test_a_paper_keeps_its_order_and_its_pages(self):
        original = pdf(3)
        source = {"sha256": sha(original), "name": "卷.pdf", "page": 2, "printedPage": 1}
        paper = [self.question(number, bank="past-papers", chapter="期末 A 卷", position=place, source=source) for place, number in enumerate(["二.1", "一.1"], 1)]
        self.assertIn("缺少原卷", self.batch(*paper).json()["detail"])
        self.assertIn("原卷共 3 页", self.batch({**paper[0], "source": {**source, "page": 4}}, files=[original]).json()["detail"])
        self.assertEqual(self.batch(*paper, files=[original]).status_code, 200)
        rows, files = self.catalog("past-papers")
        name = hashlib.md5(original).hexdigest()
        self.assertEqual([row["number"] for row in rows], ["二.1", "一.1"], "as on the paper")
        self.assertEqual(rows[0]["source"], {**source, "file": name + ".pdf", "scan": f"scans/{name}-2.jpg"})
        self.assertEqual(set(files), {f"originals/{sha(original)}.pdf", *(f"scans/{name}-{page}.jpg" for page in (1, 2, 3))})
        self.assertTrue(all(path.is_file() for path in files.values()))
        self.assertEqual(self.catalog()[0], [], "a paper is no homework")
        self.assertEqual(self.client.get("/api/homework", params={"bank": "homework-bank"}).json()["questions"], [])
        # Added by hand, without a place or a page.
        form = {"course": "光学", "chapter": "期末 A 卷", "number": "三.1", "statement": "题", "solution": "解", "publish": "true",
                "question_id": "a" * 32, "bank": "past-papers"}
        self.assertEqual(self.client.post("/api/homework", data=form).status_code, 200)
        self.assertEqual([row["position"] for row in self.catalog("past-papers")[0]], [1, 2, 3])
        # Edited in the workbench, which does not send the page.
        form.update(question_id=paper[0]["id"], number="二.1", revision="1", statement="改过")
        self.assertEqual(self.client.post("/api/homework", data=form).status_code, 200)
        self.assertEqual({key: self.catalog("past-papers")[0][0][key] for key in ("statement", "position", "source")},
                         {"statement": "改过", "position": 1, "source": rows[0]["source"]})

    def test_deleting_and_keeping_private_are_told_from_a_loss(self):
        self.batch(self.question("1.1"), self.question("1.2"), self.question("1.3"))
        gone, private = self.question("1.1"), self.question("1.2", publish=False, revision=1)
        self.assertEqual(self.batch({"id": gone["id"], "course": "光学", "revision": 1, "delete": True}, private).status_code, 200)
        self.assertEqual([row["number"] for row in self.catalog()[0]], ["1.3"])
        self.assertEqual(homework.withdrawn(self.settings), {gone["id"], private["id"]})
        self.assertEqual(len(self.client.get("/api/homework").json()["questions"]), 2)
        self.assertEqual(self.batch(gone).status_code, 200, "a deleted question can come back")
        self.assertEqual(self.catalog()[0][0]["number"], "1.1")

    def test_the_editor_can_take_figures_away_and_say_where_they_belong(self):
        form = {"course": "光学", "chapter": "第1章", "number": "1.1", "statement": "题", "solution": "解", "publish": "true", "question_id": "b" * 32}
        saved = self.client.post("/api/homework", data=form, files=[("files", ("a.png", png("a"))), ("files", ("b.png", png("b")))]).json()
        first, second = saved["attachments"]
        form.update(revision="1", role="solution", keep=json.dumps([{"file": second["file"], "name": "题图", "role": "solution"}]))
        saved = self.client.post("/api/homework", data=form, files=[("files", ("c.png", png("c")))])
        self.assertEqual([(a["name"], a.get("role")) for a in saved.json()["attachments"]], [("题图", "solution"), ("c.png", "solution")], saved.text)
        self.assertEqual(self.client.get(f"/api/homework/{'b' * 32}/files/{first['file']}", params={"course": "光学"}).status_code, 404)
        self.assertEqual(self.client.post("/api/homework", data={**form, "revision": "2", "keep": "{"}).status_code, 422)
