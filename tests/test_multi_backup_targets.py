from tests import isolation  # noqa: F401

import base64
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote

import httpx
from fastapi import FastAPI

from sonalore_app.drive_backup import DEFAULTS, DriveBackup, DriveError, drive_backup_router


class FakeWebDAV:
    def __init__(self):
        self.dirs = {"/dav", "/dav/"}
        self.files = {}
        self.puts = 0
        self.mkcols = []
        self.propfinds = []
        self.corrupt_size = False
        self.corrupt_body = False
        self.deny_read = False
        self.redirect_read = ""
        self.expected_auth = "Basic " + base64.b64encode(b"alice@example.com:nutstore-app-secret-999").decode("ascii")

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.host == "files.example.org":
            raise AssertionError("unexpected cross-origin request")
        if req.headers.get("Authorization") != self.expected_auth:
            return httpx.Response(401)
        decoded_path = unquote(req.url.path)
        if req.method == "MKCOL":
            self.mkcols.append(decoded_path)
            norm = decoded_path.rstrip("/")
            if norm in self.dirs:
                return httpx.Response(405)
            self.dirs.add(norm)
            return httpx.Response(201)
        if req.method == "PUT":
            self.puts += 1
            self.files[decoded_path] = {
                "data": b"!" * len(req.content) if self.corrupt_body else bytes(req.content),
                "reported_size": len(req.content) + (99 if self.corrupt_size else 0),
            }
            return httpx.Response(201)
        if req.method == "GET":
            if self.deny_read:
                return httpx.Response(403)
            if self.redirect_read and not req.url.query:
                return httpx.Response(302, headers={"Location": self.redirect_read})
            return httpx.Response(200, content=self.files[decoded_path]["data"])
        if req.method == "PROPFIND":
            self.propfinds.append((decoded_path, req.headers.get("Depth")))
            if decoded_path.rstrip("/") in self.dirs:
                xml = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop>'
                    "<d:resourcetype><d:collection/></d:resourcetype>"
                    "</d:prop></d:propstat></d:response></d:multistatus>"
                )
                return httpx.Response(207, text=xml, headers={"Content-Type": "application/xml"})
            if decoded_path not in self.files:
                return httpx.Response(404)
            size = self.files[decoded_path]["reported_size"]
            xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop>'
                f"<d:getcontentlength>{size}</d:getcontentlength>"
                "</d:prop></d:propstat></d:response></d:multistatus>"
            )
            return httpx.Response(207, text=xml, headers={"Content-Type": "application/xml"})
        raise AssertionError(f"Unexpected WebDAV request: {req.method} {req.url}")


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = 0
        self.heads = 0
        self.lists = 0
        self.corrupt_body = False
        self.etag_override = None
        self.requests = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        auth = req.headers.get("Authorization", "")
        content_sha = req.headers.get("x-amz-content-sha256", "")
        amz_date = req.headers.get("x-amz-date", "")
        self.requests.append((req.method, str(req.url), auth, content_sha))
        if (
            not auth.startswith("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/")
            or "SignedHeaders=" not in auth
            or "Signature=" not in auth
            or not content_sha
            or not amz_date
        ):
            return httpx.Response(403, text="<Error><Code>AccessDenied</Code></Error>")
        decoded_path = unquote(req.url.path)
        if req.method == "GET" and req.url.params.get("list-type") == "2":
            self.lists += 1
            return httpx.Response(200, text="<ListBucketResult></ListBucketResult>")
        if req.method == "PUT":
            actual_sha = hashlib.sha256(req.content).hexdigest()
            assert content_sha == actual_sha, (content_sha, actual_sha)
            self.puts += 1
            data = b"!" * len(req.content) if self.corrupt_body else bytes(req.content)
            md5_hex = hashlib.md5(data).hexdigest()
            self.objects[decoded_path] = {
                "data": data,
                "md5": md5_hex,
                "sha256": actual_sha,
            }
            return httpx.Response(200, headers={"ETag": f'"{md5_hex}"'})
        if req.method == "GET":
            return httpx.Response(200, content=self.objects[decoded_path]["data"])
        if req.method == "HEAD":
            self.heads += 1
            obj = self.objects.get(decoded_path)
            if not obj:
                return httpx.Response(404)
            headers = {"Content-Length": str(len(obj["data"]))}
            etag = obj["md5"] if self.etag_override is None else self.etag_override
            if etag:
                headers["ETag"] = f'"{etag}"'
            return httpx.Response(200, headers=headers)
        raise AssertionError(f"Unexpected S3 request: {req.method} {req.url}")


class MultiBackupTargetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.library = self.root / "library"
        self.library.mkdir()
        self.settings = SimpleNamespace(storage_root=self.library)
        self.records = SimpleNamespace(list_records=lambda: [])
        self.notes = SimpleNamespace(notes=lambda: [])
        self.manager = None

    async def asyncTearDown(self):
        if self.manager:
            await self.manager.close()
        self.tmp.cleanup()

    def make_manager(self, transport=None):
        self.manager = DriveBackup(
            self.settings,
            self.records,
            self.notes,
            directory=self.root / "private",
            transport=transport,
        )
        return self.manager

    def file(self, relative: str, data: bytes = b"synthetic content") -> Path:
        path = self.library / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    async def run_job(self, sample: bool = False) -> dict:
        self.manager.start(sample=sample)
        await self.manager.task
        return self.manager.public()["job"]

    async def test_switching_directory_clears_status_via_api_and_persists_across_restart(self):
        self.make_manager()
        self.file("光学/课件.pdf")
        first, second = self.root / "盘A", self.root / "盘B"
        second.mkdir()
        app = FastAPI()
        app.include_router(drive_backup_router(self.manager))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                    headers={"X-SonaLore-Client": "drive-backup"}) as client:
            async def configure(path):
                response = await client.post("/api/library/drive/configure", json={
                    "backend": "local_dir", "local_dir": {"target_dir": str(path)},
                })
                self.assertEqual(response.status_code, 200)
                return response.json()

            await configure(first)
            await client.post("/api/library/drive/start")
            await self.manager.task
            unchanged = await configure(first)
            self.assertTrue(unchanged["last_success"])
            self.assertEqual(unchanged["job"]["status"], "completed")
            changed = await configure(second)
            self.assertIsNone(changed["last_success"])
            self.assertIsNone(changed["job"])
            self.assertFalse(list(second.iterdir()))
        await self.manager.close()
        self.make_manager()
        self.assertIsNone(self.manager.public()["job"])
        self.assertIsNone(self.manager.public()["backends"]["local_dir"]["last_success"])
        self.assertEqual(self.manager.state["backends"]["local_dir"]["files"], {})
        self.assertEqual((await self.run_job())["uploaded"], 1)
        self.manager.configure({"backend": "webdav"})
        self.assertIsNone(self.manager.public()["job"])
        self.assertIsNone(self.manager.public()["last_success"])
        self.manager.configure({"backend": "local_dir"})
        self.assertTrue(self.manager.public()["last_success"])
        await self.manager.disconnect()
        self.assertIsNone(self.manager.public()["last_success"])
        self.assertIsNone(self.manager.public()["job"])
        self.assertTrue((second / "资料库/光学/课件.pdf").is_file())

    async def test_cloud_status_follows_account_and_location_but_survives_secret_rotation(self):
        self.file("光学/课件.pdf")
        cases = [
            ("webdav", FakeWebDAV(), {
                "url": "https://example.org/dav", "username": "alice@example.com",
                "password": "nutstore-app-secret-999",
            }, {"password": "rotated"}, {"root_path": "新目录", "username": "bob"}),
            ("s3", FakeS3(), {
                "endpoint": "https://example.org", "bucket": "backup",
                "access_key_id": "AKIAIOSFODNN7EXAMPLE", "secret_access_key": "synthetic",
            }, {"secret_access_key": "rotated"}, {"bucket": "other", "prefix": "new", "access_key_id": "new"}),
        ]
        for backend, fake, config, rotation, changes in cases:
            self.make_manager(httpx.MockTransport(fake))
            for key, value in changes.items():
                with self.subTest(backend=backend, field=key):
                    self.manager.configure({"backend": backend, backend: config})
                    self.assertEqual((await self.run_job())["status"], "completed")
                    self.manager.configure({backend: rotation})
                    self.assertTrue(self.manager.public()["last_success"])
                    self.assertTrue(self.manager.state["backends"][backend]["files"])
                    self.manager.configure({backend: {key: value}})
                    self.assertIsNone(self.manager.public()["last_success"])
                    self.assertIsNone(self.manager.public()["job"])
                    self.assertFalse(self.manager.state["backends"][backend]["files"])
            await self.manager.close()

    async def test_webdav_incremental_backup_verification_and_secret_redaction(self):
        fake = FakeWebDAV()
        self.make_manager(transport=httpx.MockTransport(fake))
        pdf_path = self.file("通信原理/讲义.pdf", b"%PDF-1.4 lecture slide")
        self.file("通信原理/上课录音/第一讲/transcript.txt", "课堂转写内容".encode("utf-8"))

        self.manager.configure(
            {
                "backend": "webdav",
                "webdav": {
                    "url": "https://dav.jianguoyun.com/dav",
                    "username": "alice@example.com",
                    "password": "nutstore-app-secret-999",
                    "root_path": "SonaLore备份",
                },
            }
        )
        pub = self.manager.public()
        self.assertEqual(pub["backend"], "webdav")
        self.assertTrue(pub["configured"])
        self.assertTrue(pub["connected"])
        self.assertTrue(pub["backends"]["webdav"]["config"]["has_password"])
        self.assertNotIn("nutstore-app-secret-999", json.dumps(pub))

        # Updating root_path without resending password preserves existing password
        self.manager.configure(
            {
                "backend": "webdav",
                "webdav": {
                    "url": "https://dav.jianguoyun.com/dav/",
                    "username": "alice@example.com",
                    "password": "",
                    "root_path": "SonaLore备份",
                },
            }
        )
        await self.manager.test_connection()

        job = await self.run_job()
        self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 2, 0), job)
        self.assertEqual(fake.puts, 2)
        self.assertIn("/dav/SonaLore备份/资料库/通信原理/讲义.pdf", fake.files)
        self.assertTrue(any(m.endswith("/SonaLore备份/资料库/通信原理/") for m in fake.mkcols))

        # The configured WebDAV server may redirect to a download URL on the same origin.
        fake.redirect_read = "?download=1"
        job = await self.run_job()
        self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 0, 2), job)
        self.assertEqual(fake.puts, 2)

        # Modifying one file uploads only the changed file
        pdf_path.write_bytes(b"%PDF-1.4 updated lecture slide v2")
        job = await self.run_job()
        self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 1, 1), job)
        self.assertEqual(fake.puts, 3)

        # Remote size mismatch fails verification
        pdf_path.write_bytes(b"%PDF-1.4 updated lecture slide v3")
        fake.corrupt_size = True
        job = await self.run_job()
        self.assertEqual((job["status"], job["failed"]), ("partial", 1), job)

        fake.corrupt_size = False
        fake.corrupt_body = True
        job = await self.run_job()
        self.assertEqual((job["status"], job["failed"]), ("partial", 1), job)
        fake.corrupt_body = False
        self.assertEqual((await self.run_job())["uploaded"], 1)
        key = "/dav/SonaLore备份/资料库/通信原理/讲义.pdf"
        remote = fake.files[key]
        self.assertEqual(remote["reported_size"], pdf_path.stat().st_size)
        remote["data"] = b"?" * len(remote["data"])
        job = await self.run_job()
        self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 1, 1), job)
        self.assertEqual(fake.files[key]["data"], pdf_path.read_bytes())

        fake.deny_read = True
        puts = fake.puts
        job = await self.run_job()
        self.assertEqual((job["status"], job["failed"], job["skipped"]), ("partial", 2, 0), job)
        self.assertEqual(fake.puts, puts)
        fake.deny_read = False
        fake.redirect_read = "https://files.example.org/download"
        job = await self.run_job()
        self.assertEqual((job["status"], job["failed"]), ("partial", 2), job)
        self.assertIn("其他来源", job["errors"][0]["message"])
        self.assertEqual(fake.puts, puts)

    async def test_s3_sigv4_headers_incremental_skip_and_secret_redaction(self):
        fake = FakeS3()
        self.make_manager(transport=httpx.MockTransport(fake))
        pdf_path = self.file("物理光学/课件.pdf", b"optics pdf bytes")
        self.file("物理光学/上课录音/一/AI修正后文本.txt", b"refined transcript")

        self.manager.configure(
            {
                "backend": "s3",
                "s3": {
                    "endpoint": "https://acct123.r2.cloudflarestorage.com",
                    "region": "auto",
                    "bucket": "sonalore-notes",
                    "access_key_id": "AKIAIOSFODNN7EXAMPLE",
                    "secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                    "prefix": "SonaLore备份",
                    "path_style": True,
                },
            }
        )
        pub = self.manager.public()
        self.assertEqual(pub["backend"], "s3")
        self.assertTrue(pub["configured"])
        self.assertTrue(pub["connected"])
        self.assertTrue(pub["backends"]["s3"]["config"]["has_secret_key"])
        self.assertNotIn("wJalrXUtnFEMI", json.dumps(pub))

        # Test connection via router endpoint
        app = FastAPI()
        app.include_router(drive_backup_router(self.manager))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/library/drive/test-connection",
                headers={"X-SonaLore-Client": "drive-backup"},
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(fake.lists, 1)

        job = await self.run_job()
        self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 2, 0), job)
        self.assertEqual(fake.puts, 2)
        self.assertIn("/sonalore-notes/SonaLore备份/资料库/物理光学/课件.pdf", fake.objects)

        # Second run skips unchanged objects after signed HEAD check
        job = await self.run_job()
        self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 0, 2), job)
        self.assertEqual(fake.puts, 2)

        # Both missing and multipart ETags require a signed read-back.
        key = "/sonalore-notes/SonaLore备份/资料库/物理光学/课件.pdf"
        for etag in ("", "ab12-3"):
            with self.subTest(etag=etag):
                fake.etag_override = etag
                fake.objects[key]["data"] = b"?" * pdf_path.stat().st_size
                job = await self.run_job()
                self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 1, 1), job)
                self.assertEqual(fake.objects[key]["data"], pdf_path.read_bytes())

        pdf_path.write_bytes(b"optics pdf bytes v2")
        fake.corrupt_body = True
        job = await self.run_job()
        self.assertEqual((job["status"], job["failed"]), ("partial", 1), job)
        fake.etag_override = None
        job = await self.run_job()
        self.assertEqual((job["status"], job["failed"]), ("partial", 1), job)

    async def test_local_same_size_corruption_with_restored_timestamp_is_repaired_after_restart(self):
        self.make_manager()
        target = self.root / "外置盘"
        source = self.file("光学/课件.pdf", b"good")
        self.manager.configure({"backend": "local_dir", "local_dir": {"target_dir": str(target)}})
        self.assertEqual((await self.run_job())["uploaded"], 1)
        await self.manager.close()
        dest = target / "资料库/光学/课件.pdf"
        original = dest.stat()
        dest.write_bytes(b"oops")
        os.utime(dest, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.make_manager()
        job = await self.run_job()
        self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 1, 0), job)
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertEqual((await self.run_job())["skipped"], 1)

    async def test_local_dir_mirroring_yuketang_and_path_safety_guards(self):
        self.make_manager()
        target_dir = self.root / "external-nas-mount" / "SonaLore备份"
        bank_dir = self.root / "yuketang-bank"
        (bank_dir / "courses.json").parent.mkdir(parents=True, exist_ok=True)
        (bank_dir / "courses.json").write_bytes(b'{"courses": [1]}')
        (bank_dir / "classrooms/101/questions").mkdir(parents=True, exist_ok=True)
        (bank_dir / "classrooms/101/questions/1.json").write_bytes(b'{"q": "interference"}')

        pdf_path = self.file("激光原理/第一章.pdf", b"laser chapter 1")
        self.file("激光原理/上课录音/一/transcript.txt", b"laser transcript")

        # Reject relative path and paths inside storage_root or private_root
        with self.assertRaises(DriveError):
            self.manager.configure({"backend": "local_dir", "local_dir": {"target_dir": "relative/path"}})
        with self.assertRaises(DriveError):
            self.manager.configure(
                {"backend": "local_dir", "local_dir": {"target_dir": str(self.library / "subbackup")}}
            )
        with self.assertRaises(DriveError):
            self.manager.configure({"backend": "local_dir", "local_dir": {"target_dir": str(self.root)}})

        self.manager.configure({"backend": "local_dir", "local_dir": {"target_dir": str(target_dir)}})
        await self.manager.test_connection()
        self.assertTrue(target_dir.is_dir())

        with patch.dict(os.environ, {"SONALORE_YUKETANG_DIR": str(bank_dir)}):
            job = await self.run_job()
            self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 4, 0), job)
            self.assertEqual(
                (target_dir / "资料库/激光原理/第一章.pdf").read_bytes(),
                b"laser chapter 1",
            )
            self.assertEqual(
                (target_dir / "雨课堂题库/classrooms/101/questions/1.json").read_bytes(),
                b'{"q": "interference"}',
            )

            # Second run skips all 4 unchanged files
            job = await self.run_job()
            self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 0, 4), job)

            # Updating one file copies only the changed file
            pdf_path.write_bytes(b"laser chapter 1 revised")
            job = await self.run_job()
            self.assertEqual((job["status"], job["uploaded"], job["skipped"]), ("completed", 1, 3), job)
            self.assertEqual(
                (target_dir / "资料库/激光原理/第一章.pdf").read_bytes(),
                b"laser chapter 1 revised",
            )


if __name__ == "__main__":
    unittest.main()
