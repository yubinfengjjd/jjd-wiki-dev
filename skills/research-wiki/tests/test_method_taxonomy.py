"""Research-domain -> analysis-purpose navigation; counts are distinct pages, never category sums."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from conftest import TAXONOMY_SOURCE, write_config, write_interface
from rwiki.lint import lint
from rwiki.method_taxonomy import (
    DATA_DOMAINS,
    DOMAIN_LABELS,
    PURPOSES,
    data_domain_errors,
    domains_for,
    purpose_errors,
    select_methods,
    taxonomy,
)
from rwiki.pages import write_page
from rwiki.server import create_app
from rwiki.store import init as init_wiki


@pytest.fixture
def taxonomy_env(tmp_path):
    from rwiki.config import load_config

    (tmp_path / 'gallery').mkdir()
    shutil.copyfile(TAXONOMY_SOURCE, tmp_path / 'taxonomy.yaml')
    config_path = write_config(tmp_path / 'config.json', tmp_path / 'wiki')
    config = load_config(config_path)
    init_wiki(config)
    return config, config_path


def analysis(config, mid, tags, purposes=None, kind='analysis', status='draft'):
    path = config.wiki_root / f'methods/{mid}.md'
    meta = {
        'type': 'method', 'id': mid, 'title': mid, 'status': status, 'tags': tags,
        'inputs': [], 'outputs': [], 'source': {'kind': 'written'},
        'license': 'none', 'cite': ['fixture'], 'favorite': False, 'method_kind': kind,
        'summary': f'{mid} answers one bounded question.',
        'data_contract': {'input': 'one row per sample', 'output': 'one estimate per group'},
    }
    if purposes is not None:
        meta['purposes'] = purposes
    write_page(path, meta, f'# {mid}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n'
                          '<!-- user:start -->\n<!-- user:end -->\n')
    return path


def test_counts_are_distinct_pages_not_overlapping_category_sums(taxonomy_env):
    config, _ = taxonomy_env
    analysis(config, 'two-domains', ['单细胞分析', '转录组'], ['降维与聚类'])
    analysis(config, 'shared-purpose', ['单细胞分析'], ['降维与聚类', '模型评价'])
    report = taxonomy(config.wiki_root)
    assert report['total'] == 2
    domains = {item['value']: item for item in report['domains']}
    assert domains['单细胞分析']['count'] == 2
    assert domains['转录组']['count'] == 1
    purposes = {item['value']: item for item in report['purposes']}
    assert purposes['降维与聚类']['count'] == 2
    assert purposes['模型评价']['count'] == 1
    # 2 + 1 + 1 + 1 overlapping memberships must not be reported as 2 methods.
    assert sum(item['count'] for item in report['domains']) > report['total']
    shared = next(item for item in domains['单细胞分析']['purposes'] if item['value'] == '降维与聚类')
    assert shared['count'] == 2


def test_domain_and_purpose_intersection_and_same_page_once(taxonomy_env):
    config, _ = taxonomy_env
    a = analysis(config, 'a', ['单细胞分析', '转录组'], ['降维与聚类'])
    b = analysis(config, 'b', ['单细胞分析'], ['模型评价'])
    c = analysis(config, 'c', ['转录组'], ['降维与聚类'])
    assert select_methods(config.wiki_root, domain='单细胞分析') == [
        'methods/a.md', 'methods/b.md']
    assert select_methods(config.wiki_root, domain='单细胞分析', purpose='降维与聚类') == [
        'methods/a.md']
    assert select_methods(config.wiki_root, purpose='降维与聚类') == [
        'methods/a.md', 'methods/c.md']
    # A page with two domain tags is returned once, never once per tag.
    assert select_methods(config.wiki_root, domain='转录组', purpose='降维与聚类') == [
        'methods/a.md', 'methods/c.md']
    assert a and b and c


def test_workflow_technical_archived_and_unclassified_are_not_analysis_cards(taxonomy_env):
    config, _ = taxonomy_env
    analysis(config, 'analysis', ['单细胞分析'], ['预处理与质量控制'])
    analysis(config, 'workflow', ['单细胞分析'], ['预处理与质量控制'], kind='workflow')
    analysis(config, 'technical', ['单细胞分析'], kind='technical')
    analysis(config, 'archived', ['单细胞分析'], ['预处理与质量控制'], status='archived')
    analysis(config, 'legacy', ['单细胞分析'])
    report = taxonomy(config.wiki_root)
    assert report['total'] == 2
    assert [item['id'] for item in report['unclassified']] == ['legacy']
    assert select_methods(config.wiki_root) == ['methods/analysis.md', 'methods/legacy.md']
    assert select_methods(config.wiki_root, domain='单细胞分析', purpose='预处理与质量控制') == [
        'methods/analysis.md']


def test_purpose_vocabulary_and_errors(taxonomy_env):
    config, _ = taxonomy_env
    page = analysis(config, 'bad', ['单细胞分析'], ['降维与聚类', '自己发明的用途'])
    from rwiki.pages import read_page
    meta, _ = read_page(page)
    errors = purpose_errors(meta)
    assert any('非法' in error and '自己发明的用途' in error for error in errors)
    meta['purposes'] = '降维与聚类'
    assert purpose_errors(meta)
    meta['purposes'] = ['降维与聚类']
    assert purpose_errors(meta) == []
    meta['method_kind'] = 'technical'
    assert any('analysis' in error for error in purpose_errors(meta))
    assert '预处理与质量控制' in PURPOSES and len(PURPOSES) == 17


def test_lint_warns_missing_purpose_but_rejects_invalid_one(taxonomy_env):
    from rwiki.lint import lint
    config, _ = taxonomy_env
    analysis(config, 'legacy', ['单细胞分析'])
    report = lint(config)
    assert any('WARN methods/legacy.md' in line and 'purposes' in line for line in report)
    assert not any('ERROR methods/legacy.md' in line for line in report)
    page = analysis(config, 'bad', ['单细胞分析'], ['不存在的用途'])
    report = lint(config)
    assert any('ERROR methods/bad.md' in line and '不存在' in line for line in report)
    assert page


def test_check_entry_prompts_missing_purpose_without_failing_or_changing_status(taxonomy_env):
    from conftest import complete_sections, run_cli
    config, config_path = taxonomy_env
    page = analysis(config, 'legacy', ['单细胞分析'])
    complete_sections(page)
    result = run_cli(config_path, 'check-entry', 'legacy')
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['passed'] is True
    assert any('purposes' in warning for warning in report['warnings'])
    from rwiki.pages import read_page
    assert read_page(page)[0]['status'] == 'draft'


def test_facts_show_purposes_for_analysis_only(taxonomy_env):
    from rwiki.facts import page_facts
    from rwiki.pages import read_page
    config, _ = taxonomy_env
    page = analysis(config, 'a', ['单细胞分析'], ['模型评价'])
    facts = page_facts(config, read_page(page)[0])
    assert '- 分析用途：模型评价' in facts
    page = analysis(config, 't', ['单细胞分析'], ['模型评价'], kind='technical')
    assert '分析用途' not in page_facts(config, read_page(page)[0])


def test_taxonomy_api_is_the_same_derivation_as_the_backend(taxonomy_env):
    config, _ = taxonomy_env
    analysis(config, 'a', ['单细胞分析', '转录组'], ['降维与聚类'])
    analysis(config, 'b', ['单细胞分析'], ['模型评价'])
    analysis(config, 'legacy', ['单细胞分析'])
    analysis(config, 'technical', ['单细胞分析'], kind='technical')
    with TestClient(create_app(config)) as client:
        response = client.get('/api/method-taxonomy')
    assert response.status_code == 200
    assert response.json() == taxonomy(config.wiki_root)
    assert response.json()['total'] == 3


def test_purpose_classification_does_not_invalidate_implementation_receipt(taxonomy_env):
    import hashlib
    import json
    from conftest import complete_sections
    from rwiki.acceptance import record_acceptance
    from rwiki.method_implementations import implementation_status
    from rwiki.pages import read_page
    config, _ = taxonomy_env
    page = analysis(config, 'evidence', ['单细胞分析'], ['降维与聚类'])
    meta, body = read_page(page)
    meta['implementations'] = [{
        'id': 'run', 'title': 'Run', 'language': 'Python',
        'entrypoint': 'code/run.py:run', 'dependencies': [],
        'verification': 'verification/run.json'}]
    write_page(page, meta, body)
    code = page.with_suffix('') / 'code'
    code.mkdir(parents=True)
    (code / 'run.py').write_text('def run(x): return x\n', encoding='utf-8')
    receipt = page.with_suffix('') / 'verification/run.json'
    receipt.parent.mkdir()
    receipt.write_text(json.dumps({
        'schema_version': 1, 'implementation': 'run', 'state': 'passed',
        'scope': 'fixture', 'command': 'python fixture.py', 'checks': ['identity'],
        'environment': {'python': 'fixture'},
        'files': {p.relative_to(page.with_suffix('')).as_posix():
                  hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (page.with_suffix('') / 'code').rglob('*') if p.is_file()},
    }), encoding='utf-8')
    complete_sections(page)
    record_acceptance(config, page)
    assert implementation_status(page)[0]['state'] == 'verified'
    meta, body = read_page(page)
    meta['purposes'] = ['降维与聚类', '模型评价']
    write_page(page, meta, body)
    # Classification metadata is not algorithm input; the code receipt stays current.
    assert implementation_status(page)[0]['state'] == 'verified'


@pytest.mark.parametrize('purpose', [
    '预处理与质量控制',
    '降维与聚类',
    '整合与批次校正',
    '注释与参考映射',
    '差异与功能分析',
    '轨迹与动态分析',
    '模型评价',
    '模型解释',
    '细胞通讯与微环境',
    '变异与表观调控',
    '生存与预后建模',
    '集合与通用统计',
    '靶点发现与药敏重定位',
    '分子对接与结构药物设计',
    '虚拟基因敲除与扰动预测',
    '调控网络、动力学与跨模态虚拟细胞',
    '虚拟细胞基准评测与反污染审计',
])
def test_each_controlled_purpose_is_accepted(taxonomy_env, purpose):
    config, _ = taxonomy_env
    page = analysis(config, 'one', ['单细胞分析'], [purpose])
    from rwiki.pages import read_page
    assert purpose_errors(read_page(page)[0]) == []


def _write_analysis(
    config,
    mid,
    tags,
    purposes=None,
    data_domains=None,
    kind='analysis',
    status='draft',
    extra_meta=None,
):
    path = config.wiki_root / f'methods/{mid}.md'
    meta = {
        'type': 'method', 'id': mid, 'title': mid, 'status': status, 'tags': tags,
        'inputs': [], 'outputs': [], 'source': {'kind': 'written'},
        'license': 'none', 'cite': ['fixture'], 'favorite': False, 'method_kind': kind,
        'summary': f'{mid} answers one bounded question.',
        'data_contract': {'input': 'one row per sample', 'output': 'one estimate per group'},
    }
    if purposes is not None:
        meta['purposes'] = purposes
    if data_domains is not None:
        meta['data_domains'] = data_domains
    if extra_meta:
        meta.update(extra_meta)
    write_page(
        path,
        meta,
        f'# {mid}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n'
        '<!-- user:start -->\n<!-- user:end -->\n',
    )
    return path


def test_data_domains_and_purposes_vocabularies():
    assert DATA_DOMAINS == (
        ('single-cell', '单细胞转录组'),
        ('spatial-omics', '空间转录组'),
        ('bulk-transcriptomics', 'Bulk 转录组'),
        ('genomics-epigenomics', '基因组与表观遗传'),
        ('clinical-prognosis', '临床与预后建模'),
        ('multi-omics', '多组学整合与泛癌'),
        ('general-viz-stats', '通用绘图与统计'),
        ('drug-design', '药物设计与结构药理'),
        ('virtual-cell', '虚拟细胞与扰动模拟'),
    )
    assert len(DATA_DOMAINS) == 9
    assert DOMAIN_LABELS == dict(DATA_DOMAINS)
    assert len(PURPOSES) == 17
    for new_purpose in (
        '细胞通讯与微环境',
        '变异与表观调控',
        '生存与预后建模',
        '集合与通用统计',
        '靶点发现与药敏重定位',
        '分子对接与结构药物设计',
        '虚拟基因敲除与扰动预测',
        '调控网络、动力学与跨模态虚拟细胞',
        '虚拟细胞基准评测与反污染审计',
    ):
        assert new_purpose in PURPOSES
        assert purpose_errors({
            'type': 'method',
            'method_kind': 'analysis',
            'purposes': [new_purpose],
        }) == []


def test_data_domain_errors_validation():
    for page_type in ('method', 'template', 'recipe', 'scenario'):
        assert data_domain_errors({'type': page_type, 'data_domains': ['single-cell', 'multi-omics', 'drug-design', 'virtual-cell']}) == []
        assert data_domain_errors({'type': page_type, 'data_domains': []}) == []
        assert data_domain_errors({'type': page_type}) == []

    for disallowed_type in ('layout', 'interface', 'project', 'source', 'chart-type'):
        errors = data_domain_errors({'type': disallowed_type, 'data_domains': ['drug-design']})
        assert errors and '只适用' in errors[0]

    assert data_domain_errors({'type': 'method', 'data_domains': 'single-cell'})
    assert data_domain_errors({'type': 'method', 'data_domains': ['']})
    assert data_domain_errors({'type': 'method', 'data_domains': [' single-cell ']})
    bad = data_domain_errors({'type': 'method', 'data_domains': ['transcriptomics']})
    assert bad and '非法数据域' in bad[0] and 'transcriptomics' in bad[0]
    bad_cadd = data_domain_errors({'type': 'method', 'data_domains': ['cadd', 'molecular-docking']})
    assert bad_cadd and '非法数据域' in bad_cadd[0] and 'cadd' in bad_cadd[0]
    bad_virtual_aliases = data_domain_errors({
        'type': 'method',
        'data_domains': ['in-silico-knockout', 'perturbation-prediction'],
    })
    assert bad_virtual_aliases and '非法数据域' in bad_virtual_aliases[0]
    assert 'in-silico-knockout' in bad_virtual_aliases[0] and 'perturbation-prediction' in bad_virtual_aliases[0]
    dup = data_domain_errors({'type': 'method', 'data_domains': ['single-cell', 'single-cell']})
    assert dup == ['data_domains 不得重复']
    dup_drug = data_domain_errors({'type': 'method', 'data_domains': ['drug-design', 'drug-design']})
    assert dup_drug == ['data_domains 不得重复']
    dup_virtual = data_domain_errors({'type': 'method', 'data_domains': ['virtual-cell', 'virtual-cell']})
    assert dup_virtual == ['data_domains 不得重复']
    dup_new_purpose = purpose_errors({
        'type': 'method',
        'method_kind': 'analysis',
        'purposes': ['虚拟基因敲除与扰动预测', '虚拟基因敲除与扰动预测'],
    })
    assert dup_new_purpose == ['purposes 不得重复']


def test_domains_for_prefers_explicit_and_maps_tags_conservatively():
    # Explicit data_domains takes precedence and deduplicates.
    assert domains_for({
        'data_domains': ['bulk-transcriptomics', 'single-cell', 'bulk-transcriptomics'],
        'tags': ['单细胞分析'],
    }) == ['bulk-transcriptomics', 'single-cell']

    # Empty explicit list falls back conservatively.
    assert domains_for({'data_domains': [], 'tags': ['单细胞分析', '转录组']}) == ['single-cell']

    # Ambiguous tags are never guessed into bulk-transcriptomics or clinical-prognosis.
    assert domains_for({'tags': ['转录组']}) == []
    assert domains_for({'tags': ['transcriptomics']}) == []
    assert domains_for({'tags': ['机器学习']}) == []
    assert domains_for({'tags': ['machine-learning', '模型解释与特征重要性']}) == []
    assert domains_for({'tags': ['单细胞分析', '转录组']}) == ['single-cell']

    # Explicit non-ambiguous legacy mappings deduplicate cleanly.
    assert domains_for({'tags': ['single-cell', '单细胞分析']}) == ['single-cell']
    assert domains_for({'tags': ['生存分析', '诊断与预测评价', 'diagnostic-roc']}) == ['clinical-prognosis']
    assert domains_for({'tags': ['multi-omics', '多组学整合']}) == ['multi-omics']
    assert domains_for({'tags': ['机器学习', '实验统计']}) == ['general-viz-stats']
    assert domains_for({'tags': ['experimental-statistics']}) == ['general-viz-stats']
    for legacy_cadd_tag in (
        'drug-design',
        'computational-drug-design',
        '计算药物设计',
        'network-pharmacology',
        '网络药理与毒理',
        'molecular-docking',
        'structural-biology',
        'cheminformatics',
        'cadd',
        '药物设计',
        '分子对接',
    ):
        assert domains_for({'tags': [legacy_cadd_tag]}) == ['drug-design'], legacy_cadd_tag
    assert domains_for({
        'tags': ['computational-drug-design', 'molecular-docking', '药物设计', '分子对接'],
    }) == ['drug-design']
    assert domains_for({
        'data_domains': ['bulk-transcriptomics'],
        'tags': ['computational-drug-design', 'cadd'],
    }) == ['bulk-transcriptomics']
    for legacy_virtual_tag in (
        'virtual-cell',
        '虚拟细胞',
        '虚拟细胞与扰动模拟',
        'in-silico-knockout',
        '虚拟敲除',
        'perturbation-prediction',
        '扰动预测',
        'gene-perturbation',
        'grn-perturbation',
        'in-silico-perturbation',
        'virtual-knockout',
    ):
        assert domains_for({'tags': [legacy_virtual_tag]}) == ['virtual-cell'], legacy_virtual_tag
    assert domains_for({
        'tags': [
            'virtual-cell',
            '虚拟细胞',
            '虚拟细胞与扰动模拟',
            'in-silico-knockout',
            '虚拟敲除',
            'perturbation-prediction',
            '扰动预测',
            'gene-perturbation',
            'grn-perturbation',
            'in-silico-perturbation',
            'virtual-knockout',
        ],
    }) == ['virtual-cell']
    assert domains_for({
        'data_domains': ['single-cell'],
        'tags': ['virtual-cell', '虚拟细胞', 'in-silico-knockout'],
    }) == ['single-cell']


def test_taxonomy_data_domains_dedup_empty_zeros_and_backward_compat(taxonomy_env):
    config, _ = taxonomy_env
    _write_analysis(
        config,
        'de-analysis',
        ['单细胞分析', '转录组'],
        purposes=['差异与功能分析', '细胞通讯与微环境'],
        data_domains=['single-cell', 'bulk-transcriptomics'],
    )
    _write_analysis(
        config,
        'survival-model',
        ['生存分析'],
        purposes=['生存与预后建模'],
        data_domains=['clinical-prognosis'],
    )
    # Ambiguous legacy page without explicit data_domains stays searchable & counted in total,
    # without fabricating a bulk-transcriptomics domain count.
    _write_analysis(config, 'ambiguous-rna', ['转录组'])
    _write_analysis(config, 'wf', ['单细胞分析'], ['差异与功能分析'], data_domains=['single-cell'], kind='workflow')
    _write_analysis(config, 'old', ['单细胞分析'], ['差异与功能分析'], data_domains=['single-cell'], status='archived')

    report = taxonomy(config.wiki_root)
    assert report['total'] == 3
    assert set(('total', 'domains', 'data_domains', 'domain_labels', 'purposes', 'unclassified')) <= set(report)
    assert report['domain_labels'] == dict(DATA_DOMAINS)
    assert [item['id'] for item in report['unclassified']] == ['ambiguous-rna']

    # Legacy domains preserved.
    legacy_domains = {item['value']: item for item in report['domains']}
    assert legacy_domains['单细胞分析']['count'] == 1
    assert legacy_domains['转录组']['count'] == 2

    # All 9 canonical data_domains present in order, with empty ones explicitly count: 0.
    assert [(item['value'], item['label']) for item in report['data_domains']] == list(DATA_DOMAINS)
    by_slug = {item['value']: item for item in report['data_domains']}
    assert by_slug['single-cell']['count'] == 1
    assert by_slug['single-cell']['purposes'] == [
        {'value': '差异与功能分析', 'count': 1},
        {'value': '细胞通讯与微环境', 'count': 1},
    ]
    assert by_slug['bulk-transcriptomics']['count'] == 1
    assert by_slug['clinical-prognosis']['count'] == 1
    for empty_slug in ('spatial-omics', 'genomics-epigenomics', 'multi-omics', 'general-viz-stats', 'drug-design', 'virtual-cell'):
        assert by_slug[empty_slug]['count'] == 0
        assert by_slug[empty_slug]['purposes'] == []

    with TestClient(create_app(config)) as client:
        response = client.get('/api/method-taxonomy')
    assert response.status_code == 200
    assert response.json() == report


def test_select_methods_supports_canonical_and_legacy_domains(taxonomy_env):
    config, _ = taxonomy_env
    _write_analysis(
        config,
        'cell-comm',
        ['单细胞分析', '转录组'],
        purposes=['细胞通讯与微环境'],
        data_domains=['single-cell', 'spatial-omics'],
    )
    _write_analysis(
        config,
        'legacy-sc',
        ['单细胞分析'],
        purposes=['降维与聚类'],
    )
    _write_analysis(
        config,
        'ambiguous-rna',
        ['转录组'],
        purposes=['差异与功能分析'],
    )

    assert select_methods(config.wiki_root, domain='single-cell') == [
        'methods/cell-comm.md',
        'methods/legacy-sc.md',
    ]
    assert select_methods(config.wiki_root, domain='spatial-omics') == ['methods/cell-comm.md']
    assert select_methods(config.wiki_root, domain='bulk-transcriptomics') == []
    assert select_methods(config.wiki_root, domain='转录组') == [
        'methods/ambiguous-rna.md',
        'methods/cell-comm.md',
    ]
    assert select_methods(config.wiki_root, domain='single-cell', purpose='细胞通讯与微环境') == [
        'methods/cell-comm.md',
    ]


def test_lint_validates_data_domains_and_new_purposes(taxonomy_env):
    config, _ = taxonomy_env
    _write_analysis(
        config,
        'good-method',
        ['单细胞分析'],
        purposes=['细胞通讯与微环境', '集合与通用统计'],
        data_domains=['single-cell', 'spatial-omics'],
    )
    _write_analysis(
        config,
        'bad-domain',
        ['单细胞分析'],
        purposes=['变异与表观调控'],
        data_domains=['not-a-domain'],
    )
    write_page(
        config.wiki_root / 'layouts/bad-layout.md',
        {
            'type': 'layout', 'id': 'bad-layout', 'title': 'bad-layout', 'status': 'pending_signoff',
            'gallery_entry': 'g', 'gallery_version': 1, 'language': 'python',
            'tags': ['单细胞分析'], 'data_domains': ['single-cell'],
            'chart_types': ['bar'], 'favorite': False, 'panels': {'A': 'bar'},
            'templates': [], 'template_panels': {},
        },
        '# bad-layout\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n',
    )
    report = lint(config)
    assert not any(line.startswith('ERROR methods/good-method.md:') for line in report)
    assert any(line.startswith('ERROR methods/bad-domain.md:') and 'not-a-domain' in line for line in report)
    assert any(line.startswith('ERROR layouts/bad-layout.md:') and 'data_domains' in line for line in report)


def test_lint_validates_template_primary_method(taxonomy_env):
    config, _ = taxonomy_env
    _write_analysis(
        config,
        'cell-type-annotation',
        ['单细胞分析'],
        purposes=['注释与参考映射'],
        data_domains=['single-cell'],
        extra_meta={'aliases': ['legacy-annot-method']},
    )
    _write_analysis(config, 'tech-helper', ['单细胞分析'], kind='technical')
    _write_analysis(config, 'archived-method', ['单细胞分析'], status='archived')
    write_page(
        config.wiki_root / 'recipes/src-recipe.md',
        {
            'type': 'recipe', 'id': 'src-recipe', 'title': 'src-recipe', 'status': 'draft',
            'source': {'id': 's', 'item': 'i', 'commit': 'c'}, 'license': 'MIT',
            'language': 'r', 'runner': 'knitr', 'entry': 'run.Rmd',
            'tags': ['单细胞分析'], 'chart_types': ['bar'], 'favorite': False,
        },
        '# src-recipe\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n',
    )

    def write_tmpl(tid, primary_method):
        meta = {
            'type': 'template', 'id': tid, 'title': tid, 'status': 'draft',
            'sources': ['recipes/src-recipe'], 'panels': [], 'language': 'r',
            'tags': ['单细胞分析'], 'chart_types': ['bar'], 'favorite': False,
        }
        if primary_method is not None:
            meta['primary_method'] = primary_method
        write_page(
            config.wiki_root / f'templates/{tid}.md',
            meta,
            f'# {tid}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n',
        )

    write_tmpl('ok-canonical', 'cell-type-annotation')
    write_tmpl('ok-typed-ref', 'methods/cell-type-annotation')
    write_tmpl('ok-alias', 'legacy-annot-method')
    write_tmpl('bad-missing', 'nonexistent-method')
    write_tmpl('bad-technical', 'tech-helper')
    write_tmpl('bad-archived', 'archived-method')
    write_tmpl('bad-empty', '')
    _write_analysis(
        config,
        'bad-pm-on-method',
        ['单细胞分析'],
        purposes=['注释与参考映射'],
        extra_meta={'primary_method': 'cell-type-annotation'},
    )

    report = lint(config)
    assert not any(line.startswith('ERROR templates/ok-canonical.md:') for line in report)
    assert not any(line.startswith('ERROR templates/ok-typed-ref.md:') for line in report)
    assert not any(line.startswith('ERROR templates/ok-alias.md:') for line in report)
    assert any(line.startswith('ERROR templates/bad-missing.md:') and 'primary_method' in line for line in report)
    assert any(line.startswith('ERROR templates/bad-technical.md:') and 'analysis' in line for line in report)
    assert any(line.startswith('ERROR templates/bad-archived.md:') and '已归档' in line for line in report)
    assert any(line.startswith('ERROR templates/bad-empty.md:') and 'primary_method' in line for line in report)
    assert any(line.startswith('ERROR methods/bad-pm-on-method.md:') and 'primary_method' in line for line in report)


def test_lint_validates_method_render_bridges(taxonomy_env):
    config, _ = taxonomy_env
    write_interface(
        config.wiki_root,
        'render-dotplot-long',
        {'gene': {'type': 'str', 'description': '基因名'}, 'expr': {'type': 'float', 'description': '平均表达'}},
        '点图长表',
    )
    _write_analysis(
        config,
        'ok-bridge',
        ['单细胞分析'],
        purposes=['注释与参考映射'],
        extra_meta={
            'render_bridges': [{
                'interface': 'render-dotplot-long',
                'from_output': 'scrna-annotated-cells',
                'extractor_note': '按细胞类型聚合平均表达并转为长表。',
            }],
        },
    )
    _write_analysis(
        config,
        'bad-missing-iface',
        ['单细胞分析'],
        purposes=['注释与参考映射'],
        extra_meta={
            'render_bridges': [{
                'interface': 'missing-render-iface',
                'from_output': 'scrna-annotated-cells',
                'extractor_note': '提取平均表达。',
            }],
        },
    )
    _write_analysis(
        config,
        'bad-schema',
        ['单细胞分析'],
        purposes=['注释与参考映射'],
        extra_meta={
            'render_bridges': [{
                'interface': 'render-dotplot-long',
                'from_output': '',
                'extractor_note': '提取平均表达。',
            }],
        },
    )
    _write_analysis(
        config,
        'bad-type',
        ['单细胞分析'],
        purposes=['注释与参考映射'],
        extra_meta={'render_bridges': 'not-a-list'},
    )
    write_page(
        config.wiki_root / 'recipes/src-r.md',
        {
            'type': 'recipe', 'id': 'src-r', 'title': 'src-r', 'status': 'draft',
            'source': {'id': 's', 'item': 'i', 'commit': 'c'}, 'license': 'MIT',
            'language': 'r', 'runner': 'knitr', 'entry': 'run.Rmd',
            'tags': ['单细胞分析'], 'chart_types': ['bar'], 'favorite': False,
        },
        '# src-r\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n',
    )
    write_page(
        config.wiki_root / 'templates/bad-bridge-on-tmpl.md',
        {
            'type': 'template', 'id': 'bad-bridge-on-tmpl', 'title': 'bad-bridge-on-tmpl', 'status': 'draft',
            'sources': ['recipes/src-r'], 'panels': [], 'language': 'r',
            'tags': ['单细胞分析'], 'chart_types': ['bar'], 'favorite': False,
            'render_bridges': [],
        },
        '# bad-bridge-on-tmpl\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n',
    )

    report = lint(config)
    assert not any(line.startswith('ERROR methods/ok-bridge.md:') for line in report)
    assert any(
        line.startswith('ERROR methods/bad-missing-iface.md:') and 'missing-render-iface' in line
        for line in report
    )
    assert any(line.startswith('ERROR methods/bad-schema.md:') and 'from_output' in line for line in report)
    assert any(line.startswith('ERROR methods/bad-type.md:') and 'render_bridges' in line for line in report)
    assert any(line.startswith('ERROR templates/bad-bridge-on-tmpl.md:') and 'render_bridges' in line for line in report)


def test_drug_design_domain_and_cadd_purposes_end_to_end(taxonomy_env):
    config, _ = taxonomy_env
    _write_analysis(
        config,
        'protein-ligand-docking',
        ['computational-drug-design'],
        purposes=['分子对接与结构药物设计'],
        data_domains=['drug-design'],
    )
    _write_analysis(
        config,
        'legacy-cadd-screen',
        ['computational-drug-design'],
        purposes=['靶点发现与药敏重定位'],
    )

    assert select_methods(config.wiki_root, domain='drug-design') == [
        'methods/legacy-cadd-screen.md',
        'methods/protein-ligand-docking.md',
    ]
    assert select_methods(
        config.wiki_root,
        domain='drug-design',
        purpose='分子对接与结构药物设计',
    ) == ['methods/protein-ligand-docking.md']
    assert select_methods(
        config.wiki_root,
        domain='drug-design',
        purpose='靶点发现与药敏重定位',
    ) == ['methods/legacy-cadd-screen.md']

    report = taxonomy(config.wiki_root)
    by_slug = {item['value']: item for item in report['data_domains']}
    assert by_slug['drug-design']['label'] == '药物设计与结构药理'
    assert by_slug['drug-design']['count'] == 2
    assert by_slug['drug-design']['purposes'] == [
        {'value': '靶点发现与药敏重定位', 'count': 1},
        {'value': '分子对接与结构药物设计', 'count': 1},
    ]

    with TestClient(create_app(config)) as client:
        response = client.get('/api/method-taxonomy')
    assert response.status_code == 200
    assert response.json() == report

    _write_analysis(
        config,
        'bad-cadd-dup-domain',
        ['computational-drug-design'],
        purposes=['分子对接与结构药物设计', '分子对接与结构药物设计'],
        data_domains=['drug-design', 'drug-design'],
    )
    _write_analysis(
        config,
        'bad-cadd-alias-as-domain',
        ['computational-drug-design'],
        purposes=['靶点发现与药敏重定位'],
        data_domains=['molecular-docking'],
    )

    lint_report = lint(config)
    assert not any(line.startswith('ERROR methods/protein-ligand-docking.md:') for line in lint_report)
    assert not any(line.startswith('ERROR methods/legacy-cadd-screen.md:') for line in lint_report)
    assert any(
        line.startswith('ERROR methods/bad-cadd-dup-domain.md:') and 'data_domains 不得重复' in line
        for line in lint_report
    )
    assert any(
        line.startswith('ERROR methods/bad-cadd-dup-domain.md:') and 'purposes 不得重复' in line
        for line in lint_report
    )
    assert any(
        line.startswith('ERROR methods/bad-cadd-alias-as-domain.md:') and 'molecular-docking' in line
        for line in lint_report
    )


def test_drug_design_controlled_legacy_tags_four_pages_taxonomy_and_hubs(taxonomy_env):
    config, _ = taxonomy_env
    _write_analysis(
        config,
        'cadd-en-key',
        ['computational-drug-design'],
        purposes=['分子对接与结构药物设计'],
    )
    _write_analysis(
        config,
        'netpharm-en-key',
        ['network-pharmacology'],
        purposes=['靶点发现与药敏重定位'],
    )
    _write_analysis(
        config,
        'cadd-zh-label',
        ['计算药物设计'],
        purposes=['分子对接与结构药物设计'],
    )
    _write_analysis(
        config,
        'netpharm-zh-label',
        ['网络药理与毒理'],
        purposes=['靶点发现与药敏重定位'],
    )

    with TestClient(create_app(config)) as client:
        tax_resp = client.get('/api/method-taxonomy')
        assert tax_resp.status_code == 200
        tax_payload = tax_resp.json()
        by_slug = {item['value']: item for item in tax_payload['data_domains']}
        assert by_slug['drug-design']['label'] == '药物设计与结构药理'
        assert by_slug['drug-design']['count'] == 4
        assert by_slug['drug-design']['purposes'] == [
            {'value': '靶点发现与药敏重定位', 'count': 2},
            {'value': '分子对接与结构药物设计', 'count': 2},
        ]

        hubs_all = client.get('/api/method-hubs', params={'domain': 'drug-design'})
        assert hubs_all.status_code == 200
        assert sorted(m['id'] for m in hubs_all.json()['methods']) == [
            'cadd-en-key',
            'cadd-zh-label',
            'netpharm-en-key',
            'netpharm-zh-label',
        ]

        hubs_target = client.get(
            '/api/method-hubs',
            params={'domain': 'drug-design', 'purpose': '靶点发现与药敏重定位'},
        )
        assert hubs_target.status_code == 200
        assert sorted(m['id'] for m in hubs_target.json()['methods']) == [
            'netpharm-en-key',
            'netpharm-zh-label',
        ]

        hubs_dock = client.get(
            '/api/method-hubs',
            params={'domain': 'drug-design', 'purpose': '分子对接与结构药物设计'},
        )
        assert hubs_dock.status_code == 200
        assert sorted(m['id'] for m in hubs_dock.json()['methods']) == [
            'cadd-en-key',
            'cadd-zh-label',
        ]

    # Single page with multiple CADD legacy tags deduplicates to one domain membership,
    # and explicit data_domains takes precedence over CADD legacy tags.
    _write_analysis(
        config,
        'cadd-multi-tag-dedup',
        ['computational-drug-design', '计算药物设计', 'network-pharmacology', '网络药理与毒理'],
        purposes=['分子对接与结构药物设计'],
    )
    _write_analysis(
        config,
        'explicit-override-bulk',
        ['计算药物设计', '网络药理与毒理'],
        purposes=['靶点发现与药敏重定位'],
        data_domains=['bulk-transcriptomics'],
    )

    with TestClient(create_app(config)) as client:
        tax2 = client.get('/api/method-taxonomy').json()
        by_slug2 = {item['value']: item for item in tax2['data_domains']}
        assert by_slug2['drug-design']['count'] == 5
        assert by_slug2['bulk-transcriptomics']['count'] == 1

        hubs_drug2 = client.get('/api/method-hubs', params={'domain': 'drug-design'}).json()
        ids_drug2 = [m['id'] for m in hubs_drug2['methods']]
        assert 'cadd-multi-tag-dedup' in ids_drug2
        assert 'explicit-override-bulk' not in ids_drug2
        assert len(ids_drug2) == 5

        hubs_bulk2 = client.get(
            '/api/method-hubs',
            params={'domain': 'bulk-transcriptomics', 'purpose': '靶点发现与药敏重定位'},
        ).json()
        assert [m['id'] for m in hubs_bulk2['methods']] == ['explicit-override-bulk']


def test_virtual_cell_domain_and_new_purposes_end_to_end(taxonomy_env):
    config, _ = taxonomy_env
    knockout_purpose = '虚拟基因敲除与扰动预测'
    network_purpose = '调控网络、动力学与跨模态虚拟细胞'
    benchmark_purpose = '虚拟细胞基准评测与反污染审计'
    _write_analysis(
        config,
        'virtual-benchmark-audit',
        [],
        purposes=[benchmark_purpose],
        data_domains=['virtual-cell'],
    )
    _write_analysis(
        config,
        'virtual-grn-dynamics',
        ['single-cell'],
        purposes=[network_purpose],
        data_domains=['virtual-cell'],
    )
    _write_analysis(
        config,
        'virtual-knockout-prediction',
        [],
        purposes=[knockout_purpose],
        data_domains=['virtual-cell'],
    )

    assert sorted(select_methods(config.wiki_root, domain='virtual-cell')) == [
        'methods/virtual-benchmark-audit.md',
        'methods/virtual-grn-dynamics.md',
        'methods/virtual-knockout-prediction.md',
    ]
    assert select_methods(config.wiki_root, domain='virtual-cell', purpose=knockout_purpose) == [
        'methods/virtual-knockout-prediction.md',
    ]
    assert select_methods(config.wiki_root, domain='virtual-cell', purpose=network_purpose) == [
        'methods/virtual-grn-dynamics.md',
    ]
    assert select_methods(config.wiki_root, domain='virtual-cell', purpose=benchmark_purpose) == [
        'methods/virtual-benchmark-audit.md',
    ]

    report = taxonomy(config.wiki_root)
    by_slug = {item['value']: item for item in report['data_domains']}
    assert by_slug['virtual-cell']['label'] == '虚拟细胞与扰动模拟'
    assert by_slug['virtual-cell']['count'] == 3
    assert by_slug['virtual-cell']['purposes'] == [
        {'value': knockout_purpose, 'count': 1},
        {'value': network_purpose, 'count': 1},
        {'value': benchmark_purpose, 'count': 1},
    ]

    valid_lint = lint(config)
    assert not any(line.startswith('ERROR ') for line in valid_lint)

    with TestClient(create_app(config)) as client:
        response = client.get('/api/method-taxonomy')
    assert response.status_code == 200
    assert response.json() == report

    _write_analysis(
        config,
        'bad-vc-dup-domain',
        [],
        purposes=[knockout_purpose, knockout_purpose],
        data_domains=['virtual-cell', 'virtual-cell'],
    )
    _write_analysis(
        config,
        'bad-vc-alias-as-domain',
        [],
        purposes=[network_purpose],
        data_domains=['in-silico-knockout', 'perturbation-prediction'],
    )

    lint_report = lint(config)
    assert any(
        line.startswith('ERROR methods/bad-vc-dup-domain.md:') and 'data_domains 不得重复' in line
        for line in lint_report
    )
    assert any(
        line.startswith('ERROR methods/bad-vc-dup-domain.md:') and 'purposes 不得重复' in line
        for line in lint_report
    )
    assert any(
        line.startswith('ERROR methods/bad-vc-alias-as-domain.md:') and '非法数据域' in line
        and 'in-silico-knockout' in line and 'perturbation-prediction' in line
        for line in lint_report
    )

    override_page = _write_analysis(
        config,
        'explicit-override-single-cell',
        ['virtual-cell', '虚拟细胞', 'in-silico-knockout'],
        purposes=[knockout_purpose],
        data_domains=['single-cell'],
    )
    from rwiki.pages import read_page
    assert domains_for(read_page(override_page)[0]) == ['single-cell']


def test_virtual_cell_controlled_legacy_tags_taxonomy_and_hubs(taxonomy_env):
    config, _ = taxonomy_env
    knockout_purpose = '虚拟基因敲除与扰动预测'
    network_purpose = '调控网络、动力学与跨模态虚拟细胞'
    benchmark_purpose = '虚拟细胞基准评测与反污染审计'
    _write_analysis(config, 'virtual-en-key', ['virtual-cell'], purposes=[knockout_purpose])
    _write_analysis(config, 'virtual-zh-label', ['虚拟细胞'], purposes=[network_purpose])
    _write_analysis(config, 'knockout-en-key', ['in-silico-knockout'], purposes=[knockout_purpose])
    _write_analysis(config, 'perturb-zh-label', ['扰动预测'], purposes=[benchmark_purpose])

    with TestClient(create_app(config)) as client:
        tax_resp = client.get('/api/method-taxonomy')
        assert tax_resp.status_code == 200
        tax_payload = tax_resp.json()
        by_slug = {item['value']: item for item in tax_payload['data_domains']}
        assert by_slug['virtual-cell']['label'] == '虚拟细胞与扰动模拟'
        assert by_slug['virtual-cell']['count'] == 4
        assert by_slug['virtual-cell']['purposes'] == [
            {'value': knockout_purpose, 'count': 2},
            {'value': network_purpose, 'count': 1},
            {'value': benchmark_purpose, 'count': 1},
        ]

        hubs_all = client.get('/api/method-hubs', params={'domain': 'virtual-cell'})
        assert hubs_all.status_code == 200
        assert sorted(m['id'] for m in hubs_all.json()['methods']) == [
            'knockout-en-key',
            'perturb-zh-label',
            'virtual-en-key',
            'virtual-zh-label',
        ]

        for purpose, expected in (
            (knockout_purpose, ['knockout-en-key', 'virtual-en-key']),
            (network_purpose, ['virtual-zh-label']),
            (benchmark_purpose, ['perturb-zh-label']),
        ):
            hubs = client.get('/api/method-hubs', params={'domain': 'virtual-cell', 'purpose': purpose})
            assert hubs.status_code == 200
            assert sorted(m['id'] for m in hubs.json()['methods']) == expected

    _write_analysis(
        config,
        'virtual-multi-tag-dedup',
        [
            'virtual-cell',
            '虚拟细胞',
            '虚拟细胞与扰动模拟',
            'in-silico-knockout',
            '虚拟敲除',
            'perturbation-prediction',
            '扰动预测',
            'gene-perturbation',
            'grn-perturbation',
            'in-silico-perturbation',
            'virtual-knockout',
        ],
        purposes=[knockout_purpose],
    )
    _write_analysis(
        config,
        'explicit-override-single-cell',
        ['virtual-cell', '虚拟细胞', 'in-silico-knockout'],
        purposes=[knockout_purpose],
        data_domains=['single-cell'],
    )

    with TestClient(create_app(config)) as client:
        tax2 = client.get('/api/method-taxonomy').json()
        by_slug2 = {item['value']: item for item in tax2['data_domains']}
        assert by_slug2['virtual-cell']['count'] == 5
        assert by_slug2['single-cell']['count'] == 1

        hubs_virtual2 = client.get('/api/method-hubs', params={'domain': 'virtual-cell'}).json()
        ids_virtual2 = [m['id'] for m in hubs_virtual2['methods']]
        assert 'virtual-multi-tag-dedup' in ids_virtual2
        assert 'explicit-override-single-cell' not in ids_virtual2
        assert len(ids_virtual2) == 5

        hubs_single2 = client.get(
            '/api/method-hubs',
            params={'domain': 'single-cell', 'purpose': knockout_purpose},
        ).json()
        assert [m['id'] for m in hubs_single2['methods']] == ['explicit-override-single-cell']
