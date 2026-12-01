from tests import isolation
import unittest
from unittest.mock import patch

from sonalore_app.note_budget import pack_complete_items, require_budget, request_budget
from sonalore_app.agy_cli import _request_arguments
from sonalore_app.ai import AIRequestError


def config(window=1048576, transport='agy_cli'):
    return {'ai':{'summary_provider':{'transport':transport,'model':'gemini-3.8-flash-high',
        'cli_model':'gemini-3.8-flash-high','context_window':window,'max_output_tokens':16384}}}


class NoteBudgetTests(unittest.TestCase):
    def test_note_runtime_wait_policy_does_not_mutate_saved_settings_or_model(self):
        from sonalore_app.note_runtime import note_runtime_config
        original=config();original['ai']['summary_provider']['cli_timeout_seconds']=1800
        runtime=note_runtime_config(original)
        self.assertEqual(original['ai']['summary_provider']['cli_timeout_seconds'],1800)
        self.assertEqual(runtime['ai']['summary_provider']['cli_timeout_seconds'],0)
        self.assertEqual(runtime['ai']['summary_provider']['cli_model'],original['ai']['summary_provider']['cli_model'])

    def test_revision_uses_saved_long_window_and_reports_components_when_too_small(self):
        payload={'draft':'正文'*16000,'review':'审查'*8000,'evidence':'原资料'*46000,'latex_draft':'公式'*12000}
        budget=require_budget('修订完整笔记',payload,config())
        self.assertGreater(budget['estimated_total'],256000)
        self.assertLess(budget['estimated_total'],1048576)
        self.assertEqual(budget['output_reserve'],32768)
        with self.assertRaisesRegex(ValueError,'256,000.*尚未发送'):
            require_budget('修订完整笔记',payload,config(256000))
        self.assertEqual(request_budget('',{},config(1048576,'api'))['output_reserve'],16384)

    def test_packing_accounts_for_evidence_not_just_short_source_text(self):
        items=[{'id':i,'text':'完整来源','page':'课件'*18000} for i in range(4)]
        groups=pack_complete_items(items,lambda group:{'evidence':group},'识别',config(131072),lambda group:len(group)*500)
        self.assertEqual([len(group) for group in groups],[1,1,1,1])
        self.assertEqual([item for group in groups for item in group],items)
        bigger=pack_complete_items(items,lambda group:{'evidence':group},'识别',config(),lambda group:len(group)*500)
        self.assertEqual(bigger,[items])

    def test_output_budget_still_bounds_batches_with_one_million_input_tokens(self):
        items=list(range(100))
        groups=pack_complete_items(items,lambda group:{'ids':group},'',config(),lambda group:len(group)*1000)
        self.assertEqual([item for group in groups for item in group],items)
        self.assertTrue(all(len(group)*1000<=16384*.8 for group in groups))
        smaller=config();smaller['ai']['summary_provider']['max_output_tokens']=8000
        small_groups=pack_complete_items(items,lambda group:{'ids':group},'',smaller,lambda group:len(group)*1000)
        self.assertGreater(len(small_groups),len(groups))
        with self.assertRaisesRegex(ValueError,'单个完整'):
            pack_complete_items([1],lambda group:{'evidence':'原文'*600000},'',config(),lambda group:1000)

    def test_cli_accepts_over_900000_characters_when_token_budget_fits(self):
        from tests.agy_fixtures import available_material_sandbox
        provider=config()['ai']['summary_provider']
        with patch('sonalore_app.agy_cli.executable',return_value='/test/agy'), available_material_sandbox('sonalore_app.agy_cli'):
            args=_request_arguments('只返回OK',{'source':'abc '*250000},provider)
            self.assertIsNotNone(args)
        provider['context_window']=256000
        with self.assertRaises(AIRequestError) as caught:
            _request_arguments('只返回OK',{'source':'abc '*250000},provider)
        self.assertEqual(caught.exception.kind,'input_too_long')
        self.assertFalse(caught.exception.retriable)


if __name__=='__main__':unittest.main()
