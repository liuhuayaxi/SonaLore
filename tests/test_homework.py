import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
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
            self.assertEqual(client.get("/api/homework").json()["questions"][0]["attachments"], q["attachments"])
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
