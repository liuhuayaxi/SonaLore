from tests import isolation
import unittest

from sonalore_app.note_budget import pack_complete_items, require_budget, request_budget


def config(window=1048576, transport='api'):
    return {'ai':{'summary_provider':{'transport':transport,'model':'gemini-3.8-flash-high',
        'base_url':'https://gateway.invalid/v1','context_window':window,'max_output_tokens':16384}}}


class NoteBudgetTests(unittest.TestCase):

    def test_revision_uses_saved_long_window_and_reports_components_when_too_small(self):
        payload={'draft':'正文'*16000,'review':'审查'*8000,'evidence':'原资料'*53000,'latex_draft':'公式'*12000}
        budget=require_budget('修订完整笔记',payload,config())
        self.assertGreater(budget['estimated_total'],256000)
        self.assertLess(budget['estimated_total'],1048576)
        self.assertEqual(budget['output_reserve'],16384)
        with self.assertRaisesRegex(ValueError,'256,000.*尚未发送'):
            require_budget('修订完整笔记',payload,config(256000))
        self.assertEqual(request_budget('',{},config(1048576,'api'))['output_reserve'],16384)

    def test_packing_accounts_for_evidence_not_just_short_source_text(self):
        items=[{'id':i,'text':'完整来源','page':'课件'*30000} for i in range(4)]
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



if __name__=='__main__':unittest.main()
