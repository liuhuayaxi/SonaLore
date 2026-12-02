from tests import isolation  # noqa: F401
import copy
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from sonalore_app import review_scope as scope


def lesson_scope():
    return {'enabled':True,'version':scope.VERSION,'items':[
        {'id':'gain','text':'掌握阈值增益','level':'mastery','page':2},
        {'id':'gamma','text':'了解光限制因子','level':'familiarity','page':2},
        {'id':'future','text':'掌握下一章探测器原理','level':'mastery','page':2}]}


def plan():
    return {'knowledge':[
        {'id':'k1','topic':'阈值增益','kind':'new_development','sources':['S1'],'objective_ids':['gain'],
         'parameter_only_objective_ids':['gamma'],'scope_level':'mastery','formula_policy':'required_as_needed'},
        {'id':'k2','topic':'光限制因子','kind':'new_development','sources':['S1'],'objective_ids':['gamma'],
         'scope_level':'familiarity','formula_policy':'no_standalone_formulas'}],
        'figures':[],'objective_coverage':[
            {'objective_id':'gain','relevance':'relevant','sources':['S1'],'evidence_quote':'阈值增益'},
            {'objective_id':'gamma','relevance':'relevant','sources':['S1'],'evidence_quote':'光限制因子'},
            {'objective_id':'future','relevance':'not_this_part','sources':[],'reason':'本课没有涉及探测器'}]}


BLOCKS = [{'source':'S1','text':'本课讲阈值增益，光限制因子只需知道含义。'}]


class ScopePlanTests(unittest.TestCase):
    def validate(self, value): return scope.validate_plan(value,{'S1'},lesson_scope(),BLOCKS)

    def test_literal_joined_excerpts_select_one_without_changing_source_decisions(self):
        blocks=[{'source':'S1','text':'本节首先介绍光学谐振腔如何提供反馈。'},
                {'source':'S2','text':'随后说明分布反馈光栅能够选择特定的振荡波长。'}]
        original={'objective_coverage':[{'objective_id':'feedback','relevance':'relevant','sources':['S1','S2'],
            'evidence_quote':'本节首先介绍光学谐振腔如何提供反馈。...随后说明分布反馈光栅能够选择特定的振荡波长。'}]}
        fixed=scope.canonical_evidence_quotes(original,blocks)
        self.assertEqual(fixed['objective_coverage'][0]['evidence_quote'],blocks[1]['text'])
        self.assertEqual(fixed['objective_coverage'][0]['sources'],['S1','S2'])
        self.assertEqual(fixed['objective_coverage'][0]['relevance'],'relevant')
        self.assertIn('...',original['objective_coverage'][0]['evidence_quote'])
        self.assertEqual(fixed['literal_quote_resolutions'][0]['literal_source'],'S2')
        invented=copy.deepcopy(original)
        invented['objective_coverage'][0]['evidence_quote']='本节首先介绍光学谐振腔如何提供反馈。...没有出现在转写中的虚构结论与公式。'
        self.assertEqual(scope.canonical_evidence_quotes(invented,blocks),invented)
        adjacent=copy.deepcopy(original)
        adjacent['objective_coverage'][0]['evidence_quote']=blocks[0]['text']+blocks[1]['text']
        fixed=scope.canonical_evidence_quotes(adjacent,blocks)
        self.assertEqual(fixed['objective_coverage'][0]['evidence_quote'],blocks[1]['text'])
        nonadjacent=[blocks[0],{'source':'S3','text':'真实但没有被引用的中间原文'},blocks[1]]
        self.assertEqual(scope.canonical_evidence_quotes(adjacent,nonadjacent),adjacent)

    def test_mastery_parameter_symbol_does_not_force_familiarity_derivation(self):
        self.validate(plan())

    def test_future_mastery_is_not_forced_into_current_lesson(self):
        value=plan();self.validate(value)
        self.assertFalse(any('future' in k['objective_ids'] for k in value['knowledge']))

    def test_relevant_mastery_cannot_disappear_from_plan(self):
        value=plan();value['knowledge']=value['knowledge'][1:]
        with self.assertRaisesRegex(ValueError,'掌握要求缺少'):self.validate(value)

    def test_fabricated_objective_id_and_quote_are_rejected(self):
        value=plan();value['knowledge'][0]['objective_ids']=['invented']
        with self.assertRaisesRegex(ValueError,'无效学习要求'):self.validate(value)
        value=plan();value['objective_coverage'][0]['evidence_quote']='本节完全不存在的句子'
        with self.assertRaisesRegex(ValueError,'逐字课堂证据'):self.validate(value)
        value['objective_coverage'][1]['evidence_quote']='另一段不存在的引用'
        self.assertEqual([row['objective_id'] for row in scope.literal_quote_diagnostics(value,BLOCKS)],['gain','gamma'])

    def test_familiarity_cannot_be_upgraded_or_mixed_into_mastery(self):
        for mutation in ('upgrade','formula','mix'):
            value=plan()
            if mutation=='upgrade':value['knowledge'][1]['scope_level']='mastery'
            elif mutation=='formula':value['knowledge'][1]['formula_policy']='required_as_needed'
            else:value['knowledge'][0]['objective_ids'].append('gamma')
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):self.validate(value)

    def test_every_original_requirement_needs_explicit_relevance(self):
        value=plan();value['objective_coverage'].pop()
        with self.assertRaisesRegex(ValueError,'覆盖清单缺少'):self.validate(value)

    def test_familiarity_only_figure_is_rejected(self):
        value=plan();value['figures']=[{'objective_ids':['gamma']}]
        with self.assertRaisesRegex(ValueError,'独立教学图'):self.validate(value)

    def test_merged_parts_retain_relevance_and_source_evidence(self):
        other=copy.deepcopy(plan())
        for row in other['objective_coverage']:row.update(relevance='not_this_part',sources=[],evidence_quote='')
        merged=scope.merge_coverage([other,plan()],lesson_scope())
        self.assertEqual(merged[0]['relevance'],'relevant');self.assertEqual(merged[0]['sources'],['S1'])
        self.assertEqual(merged[-1]['relevance'],'not_this_part')


class ScopeBodyAndReviewTests(unittest.TestCase):
    def test_understand_only_prose_and_mastery_formula_pass(self):
        markdown='<!-- knowledge:k1 -->阈值增益定义，Gamma只作为必要参数。 $$g=1/\\Gamma$$<!-- /knowledge:k1 -->\n<!-- knowledge:k2 -->光限制因子描述光场与增益区的重叠程度。<!-- /knowledge:k2 -->'
        self.assertEqual(scope.depth_issues(markdown,plan(),lesson_scope()),[])

    def test_formula_bleed_and_formula_outside_scoped_blocks_are_blocking(self):
        markdown='<!-- knowledge:k1 -->阈值条件<!-- /knowledge:k1 -->\n<!-- knowledge:k2 -->$$\\Gamma=\\int E^2$$<!-- /knowledge:k2 -->'
        self.assertTrue(any('了解项' in i['problem'] for i in scope.depth_issues(markdown,plan(),lesson_scope())))
        markdown='<!-- knowledge:k1 -->阈值条件<!-- /knowledge:k1 -->\n<!-- knowledge:k2 -->概念<!-- /knowledge:k2 -->\n$$J_{th}=1$$'
        self.assertTrue(any('未关联' in i['problem'] for i in scope.depth_issues(markdown,plan(),lesson_scope())))

    def test_missing_or_duplicate_knowledge_blocks_fail(self):
        for markdown in ('no markers','<!-- knowledge:k1 -->a<!-- /knowledge:k1 -->'*2):
            self.assertTrue(scope.depth_issues(markdown,plan(),lesson_scope()))

    def test_generic_passed_flag_does_not_count_as_scope_review(self):
        with self.assertRaisesRegex(ValueError,'学习要求深度核对'):
            scope.validate_review({'status':'passed'},lesson_scope(),['gain'])

    def test_scope_violation_forces_revision_even_when_model_says_passed(self):
        result={'status':'passed','viewed_pages':[4], 'issues':[], 'scope_policy_checked':True,
                'scope_findings':[{'objective_id':'gamma','status':'familiarity_expanded','page':4,'evidence':'第4页包含独立Gamma积分推导'}]}
        scope.validate_review(result,lesson_scope(),['gamma'])
        self.assertEqual(result['status'],'needs_revision');self.assertEqual(result['issues'][0]['severity'],'blocking')

    def test_review_cannot_omit_relevant_objective_id(self):
        with self.assertRaisesRegex(ValueError,'遗漏本批'):
            scope.validate_review({'scope_policy_checked':True,'scope_findings':[]},lesson_scope(),['gain'])


class ScopeLatexBodyTests(unittest.TestCase):
    def body(self, familiarity='光限制因子描述重叠程度，符号为 $\\Gamma$。', mastery=None):
        return ('% knowledge:k1\n'+(mastery or '阈值增益：\\[g=1/\\Gamma\\]')+
                '\n% /knowledge:k1\n% knowledge:k2\n'+familiarity+'\n% /knowledge:k2\n')

    def check(self, body, ledger=None):
        return scope.depth_issues(body,ledger or plan(),lesson_scope(),source_format='latex')

    def test_mastery_formulas_and_simple_familiarity_parameter_symbols_pass(self):
        text=self.body(r'光限制因子用 \(\Gamma\) 表示；阈值电流密度记为 $J_{th}$。',
                       r'阈值增益满足 \begin{equation}g=\frac{1}{\Gamma}\end{equation}')
        self.assertEqual(self.check(text),[])

    def test_familiarity_display_math_in_each_common_environment_is_blocking(self):
        for formula in (r'$$\Gamma=1$$',r'\[\Gamma=1\]',
                        r'\begin{equation*}\Gamma=1\end{equation*}',
                        r'\begin{align}\Gamma&=1\end{align}',
                        r'\begin{gather*}\Gamma=1\end{gather*}'):
            with self.subTest(formula=formula):
                self.assertTrue(any('了解项包含独立公式' in i['problem'] for i in self.check(self.body(formula))))

    def test_familiarity_inline_relations_fractions_and_integrals_are_blocking(self):
        for formula in (r'$\Gamma=1$',r'\(\Gamma\approx 1\)',r'$\frac{E_a}{E}$',
                        r'\(\int E^2\,dx\)',r'$\dfrac{1}{2}$',r'\(x\le 1\)',
                        r'\ensuremath{\frac{1}{2}}'):
            with self.subTest(formula=formula):
                self.assertTrue(any('了解项包含独立公式' in i['problem'] for i in self.check(self.body(formula))))

    def test_unconfirmed_latex_cannot_expand_into_formula_or_image(self):
        ledger=plan();ledger['knowledge'][1]['scope_level']='unconfirmed'
        issues=self.check(self.body(r'\(J=\frac{I}{A}\)\CourseFigure{fig}{图}{说明}'),ledger)
        self.assertTrue(any('范围待核对项包含独立公式' in i['problem'] for i in issues))
        self.assertTrue(any('范围待核对项展开了独立教学图' in i['problem'] for i in issues))

    def test_familiarity_latex_images_are_blocking(self):
        for image in (r'\CourseFigure{fig}{图}{说明}',r'\includegraphics[width=\linewidth]{asset.png}'):
            with self.subTest(image=image):
                self.assertTrue(any('了解项展开了独立教学图' in i['problem'] for i in self.check(self.body(image))))

    def test_display_outside_blocks_is_blocking_but_no_blanket_fraction_scan(self):
        for formula in (r'\[g=1\]',r'$$g=1$$',r'\begin{align*}g&=1\end{align*}'):
            self.assertTrue(any('未关联' in i['problem'] for i in self.check(self.body()+'\n'+formula)))
        self.assertEqual(self.check(self.body()+'\n'+r'\newcommand{\CoreRatio}{\frac{x}{y}}'),[])

    def test_tex_comments_are_ignored_and_escaped_percent_keeps_real_math(self):
        self.assertEqual(self.check(self.body('% 不输出的草稿公式 $$Gamma=1$$ 和 \\includegraphics{x}\n只讲含义。')+
                                    '\n% 块外注释中的 \\[x=1\\] 不会排版。'),[])
        issues=self.check(self.body(r'效率为 10\%，但 \(\Gamma=1\) 仍是公式。'))
        self.assertTrue(any('了解项包含独立公式' in i['problem'] for i in issues))
        self.assertTrue(any('没有正文内容' in i['problem'] for i in self.check(self.body('% 只有注释'))))

    def test_missing_duplicate_mismatched_unknown_and_nested_latex_markers_fail(self):
        valid=self.body()
        variants=(valid.replace('% /knowledge:k2',''),valid+valid,
                  valid.replace('% /knowledge:k2','% /knowledge:k1'),
                  valid+'% knowledge:invented\n额外内容\n% /knowledge:invented\n',
                  '% knowledge:k1\n阈值\n% knowledge:k2\n概念\n% /knowledge:k2\n% /knowledge:k1\n')
        for value in variants:
            with self.subTest(value=value):self.assertTrue(self.check(value))

    def test_markdown_nested_markers_cannot_hide_familiarity_in_mastery(self):
        markdown='<!-- knowledge:k1 -->阈值<!-- knowledge:k2 -->概念<!-- /knowledge:k2 --><!-- /knowledge:k1 -->'
        self.assertTrue(any('嵌套' in i['problem'] for i in scope.depth_issues(markdown,plan(),lesson_scope())))


class ScopeCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_whole_source_objectives_share_one_turn_and_sources_overlap_after_serial_rendering(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);sources=[];candidates=[];render_order=[];calls=[];both=asyncio.Event()
            for number in range(2):
                original=root/f'original-{number}.pdf';original.write_bytes(str(number).encode())
                source={'source_id':str(number),'course_id':'course','sha256':hashlib.sha256(original.read_bytes()).hexdigest(),
                    'path':original.name,'name':original.name,'pages':[{} for _ in range(5)]}
                sources.append(source)
                candidates.extend({'source_id':str(number),'page':p} for p in range(1,6))
            package={'category':'通信原理 C','course_id':'course','sources':sources,'learning_scope_candidates':candidates}
            def render(folder, supplied, request):
                self.assertIs(supplied,package)
                render_order.append(request['source_id'])
                image=root/f"{request['source_id']}-{request['page']}.png";image.write_bytes(b'image')
                return {'path':image.name,'page':request['page'],'sha256':hashlib.sha256(image.read_bytes()).hexdigest()}
            async def request(prompt,folder,provider,**kwargs):
                calls.append(len(kwargs['require_images']))
                if len(calls)==2:both.set()
                await asyncio.wait_for(both.wait(),1)
                return json.dumps({'items':[],'read_pages':[1,2,3,4,5]}),{'session_id':'verified', 'viewed_file_sha256': {str(p): hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in kwargs['require_images']}}
            with patch.object(scope,'PRIVATE_ROOT',root/'private'),patch.object(scope,'extract_image',side_effect=render), \
                 patch.object(scope,'request_materials',side_effect=request):
                result=await scope.prepare(package,root,{'transport': 'api', 'api_mode': 'chat_completions', 'base_url': 'https://gateway.invalid/v1','context_window':1048576,'concurrency':6})
            self.assertFalse(result['enabled']);self.assertEqual(calls,[5,5])
            self.assertEqual(render_order,['0']*5+['1']*5)
            self.assertEqual(len(list((root/'private/review-materials-cache'/scope.VERSION).glob('*.json'))),2)

    async def test_every_course_reads_ppt_requirements_but_no_sources_means_no_call(self):
        # Regression: 学习要求 used to be read only for 光电子学.
        for category in ('通信原理 C', '微型计算机原理与接口技术', '光电子器件（全英文）'):
            self.assertTrue(scope.enabled_for({'category': category}))
        self.assertFalse(scope.enabled_for({'category': ''}))
        with patch.object(scope,'request_materials',AsyncMock()) as request:
            await scope.prepare({'category':'通信原理 C','sources':[]},Path('/unused'),{})
            request.assert_not_awaited()

    def test_requirement_pages_in_other_wordings_are_candidates(self):
        from sonalore_app.review_materials import learning_scope_candidates
        pages=[{'page':1,'text':'课程简介'},{'page':2,'text':'第2章学习重点 1.了解X86'},{'page':3,'text':'Learning Goals'},
               {'page':4,'text':'AM原理要掌握的问题'},{'page':5,'text':'正文'}]
        found=learning_scope_candidates([{'source_id':'s','sha256':'a'*64,'pages':pages}])
        self.assertEqual([c['page'] for c in found],[2,3,4])

    async def test_hash_bound_visual_cache_is_reused_and_stale_sha_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);source_file=root/'original.pdf';source_file.write_bytes(b'original fixture bytes')
            sha=hashlib.sha256(source_file.read_bytes()).hexdigest()
            source={'source_id':'s','sha256':sha,'path':'original.pdf','name':'chapter.pdf','pages':[{},{}]}
            package={'category':'光电子学','course_id':'optics','sources':[source]}
            cached={'version':scope.VERSION,'source_sha256':sha,'items':[{'id':'a','page':2,'text':'了解光限制因子','level':'familiarity'}],
                    'read_pages':[2],'receipt':{'verification_method':'codex_visual_read','page_images':[{'page':2,'sha256':'b'*64}]}}
            cache_dir=root/'private/review-materials-cache'/scope.VERSION;cache_dir.mkdir(parents=True)
            cache_path=cache_dir/(sha+'.json');cache_path.write_text(json.dumps(cached))
            with patch.object(scope,'PRIVATE_ROOT',root/'private'),patch.object(scope,'request_materials',AsyncMock()) as request:
                actual=await scope.prepare(package,root,{})
                self.assertEqual(actual['items'][0]['course_id'],'optics');request.assert_not_awaited()
                cached['source_sha256']='c'*64;cache_path.write_text(json.dumps(cached))
                with self.assertRaisesRegex(ValueError,'版本不一致'):await scope.prepare(package,root,{})

    async def test_cache_without_actual_page_receipt_is_rejected(self):
        source={'sha256':'a'*64,'pages':[{}]}
        value={'version':scope.VERSION,'source_sha256':'a'*64,'items':[],'read_pages':[1],'receipt':{'verification_method':'codex_visual_read','page_images':[]}}
        with self.assertRaisesRegex(ValueError,'逐页图像摘要'):scope.validate_cache(value,source)


class BoundedPlanRepairTests(unittest.IsolatedAsyncioTestCase):
    def package(self):
        return {'sources':[],'learning_scope':lesson_scope(),'_scope_transcript_blocks':BLOCKS}

    def invalid(self):
        value=plan();value['objective_coverage'][0]['evidence_quote']='本节介绍了激光阈值和限制因子'
        return value

    def test_literal_quote_cannot_be_assembled_across_two_source_blocks(self):
        value=plan();value['objective_coverage'][0].update(sources=['S1','S2'],evidence_quote='增益光限制')
        with self.assertRaisesRegex(ValueError,'某一个S来源'):
            scope.validate_plan(value,{'S1','S2'},lesson_scope(),[
                {'source':'S1','text':'阈值增益'},{'source':'S2','text':'光限制因子'}])


if __name__=='__main__':unittest.main()


class LightlyEditedQuoteTests(unittest.TestCase):
    def test_lightly_edited_quote_keeps_a_literal_span_and_paraphrase_still_fails(self):
        from sonalore_app import review_scope as scope
        blocks=[{'source':'S1','text':'那么我们今天主要讲半导体激光器的阈值电流密度，它和有源区厚度成正比。'}]
        row={'objective_id':'o1','relevance':'relevant','sources':['S1'],
             'evidence_quote':'我们今天主要讲半导体激光器的阈值电流密度，它和有源区厚度成正比'}
        edited={'objective_coverage':[{**row,'evidence_quote':'我们今天主要讲半导体激光器的阈值电流密度,它和有源区厚度成正比'}]}
        fixed=scope.canonical_evidence_quotes(edited,blocks)['objective_coverage'][0]['evidence_quote']
        self.assertIn(fixed,blocks[0]['text']);self.assertGreaterEqual(len(fixed),16)
        paraphrase={'objective_coverage':[{**row,'evidence_quote':'老师说明阈值电流密度与有源区厚度成正比关系'}]}
        self.assertEqual(scope.canonical_evidence_quotes(paraphrase,blocks)['objective_coverage'][0]['evidence_quote'],
                         '老师说明阈值电流密度与有源区厚度成正比关系')
