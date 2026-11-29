import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qwen_asr_app import upload_routes
from qwen_asr_app.manual_course import check_manual_upload, course_time_for_upload, validated_course_time

T = {'start': '2026-11-27T08:00:00+08:00', 'end': '2026-11-27T09:35:00+08:00'}


class ManualCourseTests(unittest.TestCase):
    def test_default_ignores_course_time_for_plain_uploads(self):
        self.assertIsNone(course_time_for_upload({'course_time': T}, 'class.wav'))
        self.assertEqual(course_time_for_upload({'course_time': T}, 'smartclass_x.flac'), T)

    def test_manual_requires_flag_and_valid_times(self):
        self.assertEqual(course_time_for_upload({'manual_course': True, 'course_time': T}, 'a.m4a'), T)
        for bad in ({'start': '2026-11-27T08:00:00', 'end': T['end']}, {'start': T['end'], 'end': T['start']},
                    {'start': 'x', 'end': T['end']}, {'start': T['start'], 'end': '2026-11-27T18:00:00+08:00'}, None):
            with self.assertRaises(ValueError):
                validated_course_time({'manual_course': True, 'course_time': bad})

    def test_unknown_course_and_existing_session_refused(self):
        cfg = {'manual_course': True, 'course_time': T, 'category': '激光原理'}
        with self.assertRaises(ValueError):
            check_manual_upload({**cfg, 'category': '不存在'}, ['激光原理'], [])
        with self.assertRaises(FileExistsError):
            check_manual_upload(cfg, ['激光原理'], [{'id': 'abc123', 'category': '激光原理', 'recorded_at': T['start']}])
        self.assertEqual(check_manual_upload(cfg, ['激光原理'], [{'id': 'o', 'category': '物理光学', 'recorded_at': T['start']}]), T)
        self.assertIsNone(check_manual_upload({'category': 'x'}, [], []))

    def test_route_rejects_before_accepting(self):
        class Store:
            def list_records(self):
                return [{'id': 'abc123', 'category': '激光原理', 'recorded_at': T['start']}]
        class Jobs:
            def create(self, *a, **k):
                raise AssertionError('must not create')
        app = FastAPI(); app.include_router(upload_routes.upload_router(Jobs(), Store(), lambda *_: None))
        old = upload_routes.app_settings
        upload_routes.app_settings = type('S', (), {'categories': ['激光原理']})()
        try:
            import json
            client = TestClient(app)
            post = lambda cfg: client.post('/api/upload-jobs?background=true', files={'file': ('a.wav', b'x')},
                                           data={'config_json': json.dumps(cfg)})
            self.assertEqual(post({'manual_course': True, 'category': '激光原理', 'course_time': T}).status_code, 409)
            self.assertEqual(post({'manual_course': True, 'category': '没有', 'course_time': T}).status_code, 400)
        finally:
            upload_routes.app_settings = old


if __name__ == '__main__':
    unittest.main()
