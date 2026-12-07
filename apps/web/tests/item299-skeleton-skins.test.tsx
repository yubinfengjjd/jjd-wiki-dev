import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { api, PageDetail, PageSummary, pageCache, TemplateApplicationsResponse } from '../src/api';
import { Flow } from '../src/flow';
import { Gallery } from '../src/views/Gallery';
import { JournalSkinApplicationsView, SkinApplicationCard } from '../src/views/JournalSkinApplications';
import { TemplateInspectorDrawer } from '../src/views/TemplateInspectorDrawer';
import { PageView } from '../src/views/PageView';

const graph = { nodes: [], links: [] };
const taxonomy = { total: 0, domains: [], purposes: [], unclassified: [] };

const dataOf = (pages: PageSummary[], extra: Record<string, unknown> = {}) =>
  ({
    pages,
    hiddenPages: [],
    graph,
    flow: new Flow(graph),
    taxonomy,
    env: { titles: new Map(pages.map((p) => [p.path, p.meta.title])), hiddenSources: new Set() },
    reload: async () => {},
    removePageLocally: () => {},
    ...extra,
  }) as any;

let failed = 0;
async function check(name: string, fn: () => void | Promise<void>) {
  try {
    await fn();
    console.log(`PASS ${name}`);
  } catch (error: any) {
    failed++;
    console.error(`FAIL ${name}\n${error.stack}`);
  }
}

const templatePage = (id = 'tpl-skin-demo'): PageSummary => ({
  path: `templates/${id}.md`,
  paper_origins: [
    { workflow_id: 'wf-nature', title: 'Nature 复刻论文' },
    { workflow_id: 'wf-cell', title: 'Cell 复刻论文' },
  ],
  meta: {
    type: 'template',
    id,
    title: '骨架皮肤演示模板',
    status: 'ready',
    language: 'r',
    tags: [],
    favorite: false,
    panels: [],
    chart_types: ['umap'],
    primary_method: 'analysis-fixture',
    style_tier: 'variant',
    journal_style: 'Nature',
  },
  preview: { url: `/files/wiki/templates/${id}/preview.png`, kind: 'replay', label: '演示数据验证图' },
  workflow: { stage: 'complete', queue: null, label: '可用', reason: '', templates: [] },
});

const applicationsPayload: TemplateApplicationsResponse = {
  template_id: 'tpl-skin-demo',
  template_title: '骨架皮肤演示模板',
  count: 2,
  applications: [
    {
      workflow_id: 'wf-nature',
      paper_id: 'paper-nature',
      paper_title: 'Nature 原刊复刻论文',
      journal: 'Nature',
      year: 2026,
      doi: '10.0000/nature',
      panel_key: 'fig01/A',
      figure: 'Fig. 1',
      figure_slug: 'fig01',
      panel: '1A',
      panel_letter: 'A',
      template_disposition: 'paper_variant',
      evidence_tier: 'local_recompute',
      description: '原刊 UMAP 面板',
      skin_summary: 'Nature 原刊深蓝皮肤',
      figure_url: '/files/gallery/wf-nature/figures/fig01_replica.png',
      bbox: [0.1, 0.2, 0.5, 0.4],
      preview_url: '/files/gallery/wf-nature/figures/fig01_replica.png?w=720&bbox=0.1000,0.2000,0.5000,0.4000',
      script_path: 'code/panels/fig01_a.R',
      script_url: '/files/wiki/methods/wf-nature/code/panels/fig01_a.R',
      theme_tokens_paths: ['code/theme_tokens_wave2.R'],
      theme_tokens_urls: ['/files/wiki/methods/wf-nature/code/theme_tokens_wave2.R'],
      notes_url: '/files/wiki/methods/wf-nature/notes/fig01_notes.md',
    },
    {
      workflow_id: 'wf-cell',
      paper_id: 'paper-cell',
      paper_title: 'Cell 原刊复刻论文',
      journal: 'Cell',
      year: 2024,
      doi: '10.0000/cell',
      panel_key: 'fig02/B',
      figure: 'Fig. 2',
      figure_slug: 'fig02',
      panel: '2B',
      panel_letter: 'B',
      template_disposition: 'reuse_identical',
      evidence_tier: 'local_recompute',
      description: '整图定位说明',
      skin_summary: '',
      figure_url: '/files/gallery/wf-cell/figures/fig02_replica.png',
      bbox: null,
      preview_url: '/files/gallery/wf-cell/figures/fig02_replica.png?w=720',
      script_path: 'code/panels/fig02_b.R',
      script_url: '/files/wiki/methods/wf-cell/code/panels/fig02_b.R',
      theme_tokens_paths: [],
      theme_tokens_urls: [],
      notes_url: null,
    },
  ],
};

async function main() {
  await check('api.templateApplications builds the lazy per-template URL and forwards AbortSignal', async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    const ctrl = new AbortController();
    globalThis.fetch = (async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return { ok: true, json: async () => applicationsPayload };
    }) as any;
    await api.templateApplications('tpl skin/demo', ctrl.signal);
    assert.equal(calls[0].url, '/api/templates/tpl%20skin%2Fdemo/applications');
    assert.equal(calls[0].init?.signal, ctrl.signal);
  });

  await check('Gallery template cards render demo and journal-skin badges without any applications fetch', () => {
    const calls: string[] = [];
    globalThis.fetch = (async (url: string) => {
      calls.push(url);
      return { ok: true, json: async () => ({}) };
    }) as any;
    const page = templatePage();
    const html = renderToStaticMarkup(<Gallery data={dataOf([page])} />);
    assert.ok(html.includes('演示数据验证图'), 'template preview must be explicitly marked as demo-data validation art');
    assert.ok(html.includes('2 篇顶刊皮肤'), 'paper_origins count must be visible as journal-skin evidence');
    assert.ok(html.includes('跨论文复用示例'), 'legacy cross-paper badge must remain intact');
    assert.ok(!calls.some((url) => url.includes('/applications')), `gallery browsing must not lazy-fetch applications: ${calls.join(',')}`);
  });

  await check('JournalSkinApplications cards render bbox crop and whole-figure positioning variants', () => {
    const html = renderToStaticMarkup(<JournalSkinApplicationsView data={applicationsPayload} />);
    assert.ok(html.includes('期刊原皮肤应用') === false, 'inner view must not duplicate the outer section heading');
    assert.ok(html.includes('原刊单格裁剪'));
    assert.ok(html.includes('bbox=0.1000,0.2000,0.5000,0.4000'));
    assert.ok(html.includes('Nature 原刊深蓝皮肤'));
    assert.ok(html.includes('整图定位 · Fig. 2B'));
    assert.ok(html.includes('#/papers/wf-cell'));
    assert.ok(html.includes('整图定位说明'), 'empty skin_summary must fall back to description');
    assert.ok(html.includes('paper_variant'));
    assert.ok(html.includes('reuse_identical'));
  });

  await check('dual-tab source drawer exposes panel code and theme tokens only when tokens exist', () => {
    const withTokens = renderToStaticMarkup(
      <SkinApplicationCard app={applicationsPayload.applications[0]} defaultSourceOpen />,
    );
    assert.ok(withTokens.includes('查看原皮肤代码') || withTokens.includes('收起原皮肤代码'));
    assert.ok(withTokens.includes('面板完整源码'));
    assert.ok(withTokens.includes('配套主题令牌'));
    assert.ok(withTokens.includes('复制源码'));
    assert.ok(withTokens.includes('code/panels/fig01_a.R'));

    const tokenTab = renderToStaticMarkup(
      <SkinApplicationCard
        app={{ ...applicationsPayload.applications[0], script_path: null, script_url: null }}
        defaultSourceOpen
      />,
    );
    assert.ok(tokenTab.includes('配套主题令牌'));
    assert.ok(tokenTab.includes('复制主题令牌'));
    assert.ok(tokenTab.includes('code/theme_tokens_wave2.R'));

    const multiTokenTab = renderToStaticMarkup(
      <SkinApplicationCard
        app={{
          ...applicationsPayload.applications[0],
          script_path: null,
          script_url: null,
          theme_tokens_paths: ['code/theme_tokens.R', 'code/theme_tokens_wave2.R'],
          theme_tokens_urls: [
            '/files/wiki/methods/wf-nature/code/theme_tokens.R',
            '/files/wiki/methods/wf-nature/code/theme_tokens_wave2.R',
          ],
        }}
        defaultSourceOpen
      />,
    );
    assert.ok(multiTokenTab.includes('配套主题令牌（2）'));
    assert.ok(multiTokenTab.includes('1. theme_tokens.R → 2. theme_tokens_wave2.R'));
    assert.ok(multiTokenTab.includes('#1 · theme_tokens.R'));
    assert.ok(multiTokenTab.includes('#2 · theme_tokens_wave2.R'));
    assert.ok(
      multiTokenTab.indexOf('code/theme_tokens.R') < multiTokenTab.indexOf('code/theme_tokens_wave2.R'),
      'multi-token tab must render base theme_tokens.R before wave tokens in execution order',
    );
    assert.equal((multiTokenTab.match(/复制主题令牌/g) ?? []).length, 2, 'each token file must provide its own copy button');

    const pythonWithoutTokens = renderToStaticMarkup(
      <SkinApplicationCard
        app={{
          ...applicationsPayload.applications[1],
          script_path: 'code/panels/fig08/fig08_J.py',
          script_url: '/files/wiki/methods/wf-sun/code/panels/fig08/fig08_J.py',
          theme_tokens_paths: [],
          theme_tokens_urls: [],
        }}
        defaultSourceOpen
      />,
    );
    assert.ok(pythonWithoutTokens.includes('面板完整源码'));
    assert.ok(pythonWithoutTokens.includes('code/panels/fig08/fig08_J.py'));
    assert.ok(!pythonWithoutTokens.includes('配套主题令牌'), 'Python panel without tokens must hide Tab 2 completely');
  });

  await check('TemplateInspectorDrawer and PageView mount the shared journal-skin applications block gracefully', () => {
    const page = templatePage();
    const drawerHtml = renderToStaticMarkup(
      <TemplateInspectorDrawer target={{ path: page.path, meta: page.meta as any, paperOrigins: page.paper_origins }} onClose={() => {}} />,
    );
    assert.ok(drawerHtml.includes('期刊原皮肤应用'), 'template inspector must mount the lazy applications block');

    const detail: PageDetail = {
      ...page,
      body: '# 模板\n\n<!-- user:start -->\n<!-- user:end -->\n',
      backlinks: [],
      gallery: null,
      relations: [],
    } as PageDetail;
    pageCache.set(page.path, detail);
    const pageHtml = renderToStaticMarkup(<PageView path={page.path} data={dataOf([page])} />);
    assert.ok(pageHtml.includes('期刊原皮肤应用'), 'template detail page must mount the lazy applications block');
    assert.ok(pageHtml.indexOf('期刊原皮肤应用') < pageHtml.indexOf('reuse-note'), 'applications must sit before the reuse note');

    const empty = renderToStaticMarkup(
      <JournalSkinApplicationsView data={{ ...applicationsPayload, count: 0, applications: [] }} />,
    );
    assert.ok(empty.includes('尚未记录真实论文面板应用'), 'empty application lists must degrade gracefully');
  });

  await check('implementation uses cancellation for lazy applications and source text fetches', () => {
    const source = readFileSync(resolve(process.cwd(), 'src/views/JournalSkinApplications.tsx'), 'utf8');
    assert.ok(source.includes('new AbortController()'), 'template applications fetch must be abortable');
    assert.ok((source.match(/ctrl\.abort\(\)/g) ?? []).length >= 2, 'template and source text effects must both cancel stale requests');
    assert.ok(source.includes('api.templateApplications(templateId, ctrl.signal)'), 'applications loader must pass its AbortSignal');
  });

  if (failed > 0) process.exit(1);
}

void main();
