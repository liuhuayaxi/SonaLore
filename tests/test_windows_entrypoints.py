from tests import isolation  # noqa: F401

import importlib
import mimetypes
import sys
import unittest
from unittest.mock import patch

from sonalore_app.platform_support import register_web_mime_types


class WindowsEntrypointTests(unittest.TestCase):
    def test_service_entrypoint_imports_without_posix_resource(self):
        sys.modules.pop('sonalore_app.standby', None)
        with patch.dict(sys.modules, {'resource': None}):
            standby = importlib.import_module('sonalore_app.standby')
        self.assertTrue(callable(standby.mode))

    def test_scripts_are_served_as_javascript_whatever_the_registry_says(self):
        mimetypes.add_type('text/plain', '.mjs')
        mimetypes.add_type('text/plain', '.js')
        register_web_mime_types()
        self.assertEqual(mimetypes.guess_type('purify.es.mjs')[0], 'text/javascript')
        self.assertEqual(mimetypes.guess_type('app.js')[0], 'text/javascript')


if __name__ == '__main__':
    unittest.main()
