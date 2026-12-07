import { useCallback, useEffect, useState } from 'react';
import { api, imageOf, isFigure, isItem, LayoutMeta, MethodHubDetail, NextStepsResponse, PageDetail, pageCache, PageSummary, PageType, paperHref, safeUrl, studioHref, wikiFile } from '../api';
import type { AppData } from '../App';
import { FigureImage, TypeMark } from '../components';
import { figureLabel, isWholeSource, methodFigures, templateSourceNote } from '../figureModels';
import { methodSection, renderBody, renderMarkdown, userBlock, withoutLeadEmbeds } from '../markdown';
import { pageLink } from '../nav';
import { Chain } from './Chain';
import { DeleteTemplateModal } from '../DeleteTemplateModal';
import { InlineStudioDrawer } from './InlineStudioDrawer';
import { ItemActions, LayoutImages, MethodSource, NoteEditor, TagsEditor } from './ItemPanel';
import { JournalSkinApplications } from './JournalSkinApplications';
import { CodeButton } from '../CodeViewer';
import { RelationList } from '../RelationList';
import { adaptableTemplateRelations } from '../relations';
import { MethodOverview, MethodImplementations } from './MethodOverview';
import { allPackages, conditionFacts, entryKindLabel, pageTypeLabel, portabilityLabel, runtimeModeLabel } from '../methods';
import { sectionTargets } from '../search';

/** The list a page belongs to, for the breadcrumb; figures and hubs fall back to the gallery. */
const SECTION: Partial<Record<PageType, [string, string]>> = {
  method: ['#/methods', '分析方法库'],
  interface: ['#/resources?tab=interfaces', '资料与接口'],
  recipe: ['#/recipes', '历史归档模板'],
  source: ['#/recipes', '历史归档模板'],
  scenario: ['#/scenarios', '场景'],
};

export function PageView({ path, data, query = '' }: { path: string; data: AppData; query?: string }) {
  // A page opened from a card was prefetched, so it paints in the transition's first frame.
  const [page, setPage] = useState<PageDetail | null>(() => pageCache.get(path) ?? null);
  const [hub, setHub] = useState<MethodHubDetail | null>(null);
  const [nextSteps, setNextSteps] = useState<NextStepsResponse | null>(null);
  const [drawerTemplate, setDrawerTemplate] = useState<{ id: string; title?: string } | null>(null);
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setHub(null);
    setNextSteps(null);
    setDrawerTemplate(null);
    setShowDeleteModal(false);
    setError('');
  }, [path]);

  useEffect(() => {
    let cancelled = false;
    api.page(path).then(
      (next) => { if (!cancelled) setPage(next); },
      (e: Error) => { if (!cancelled) setError(e.message); },
    );
    return () => { cancelled = true; };
  }, [path, data.refreshNonce]);

  useEffect(() => {
    if (!page || page.meta.type !== 'method' || page.meta.method_kind !== 'analysis') return;
    if (typeof fetch !== 'function') return;
    const methodId = page.meta.id;
    const ctrl = new AbortController();
    api.methodHub(methodId, ctrl.signal)
      .then((res) => {
        if (ctrl.signal.aborted || !res || !res.id) return;
        setHub(res);
        if (res.next) setNextSteps(res.next);
      })
      .catch(() => undefined);
    api.nextSteps(methodId)
      .then((res) => {
        if (!ctrl.signal.aborted && res && res.node_id) setNextSteps(res);
      })
      .catch(() => undefined);
    return () => ctrl.abort();
  }, [page?.path, page?.meta.type, data.mutationRevision, data.refreshNonce]);

  useEffect(() => {
    if (!page) return;
    const section = new URLSearchParams(query).get('section');
    if (!section) return;
    const headings = document.querySelectorAll<HTMLElement>('.page h1, .page h2, .page h3, .page h4, .page summary');
    const targets = sectionTargets(section);
    const target = [...headings].find(heading => targets.includes(heading.textContent?.trim() ?? ''));
    if (!target) return;
    let parent = target.parentElement;
    while (parent) { if (parent instanceof HTMLDetailsElement) parent.open = true; parent = parent.parentElement; }
    target.scrollIntoView({block: 'start'});
    target.tabIndex = -1; target.focus({preventScroll: true});
  }, [page, query]);

  /** Resolves true only when the write succeeded, so forms keep their input on failure. */
  const run = useCallback(
    async (action: () => Promise<PageDetail>): Promise<boolean> => {
      setBusy(true);
      setError('');
      try {
        const next = await action();
        pageCache.set(path, next);
        setPage(next);
      } catch (e) {
        setError((e as Error).message);
        setBusy(false);
        return false;
      }
      // The write is committed; a failed refresh is reported, not mistaken for a failed write.
      try {
        await data.reload();
      } catch (e) {
        setError(`已保存，但刷新列表失败：${(e as Error).message}`);
      } finally {
        setBusy(false);
      }
      return true;
    },
    [data, path],
  );

  if (!page) return error ? <p className="notice error">{error}</p> : null;

  const { meta } = page;
  if (isWholeSource(meta)) return <p className="notice">整图来源已归档并隐藏。请从图库选择单 panel 图样或可调用模板；完整原图保留在画廊作溯源。</p>;
  const item = isItem(meta) ? meta : null;
  const analysisMethod = meta.type === 'method' && meta.method_kind === 'analysis';
  const purposeHtml = analysisMethod ? renderMarkdown(methodSection(page.body, '用途'), data.env) : '';
  const dropSections = analysisMethod
    ? (meta.data_contract ? ['用途', '输入', '输出'] : ['用途'])
    : [];
  const html = renderBody(withoutLeadEmbeds(page.body), data.env, {
    dropUser: item !== null,
    dropFacts: meta.type === 'method',
    foldMethodDetails: meta.type === 'method',
    dropSections,
  });
  const byPath = new Map(data.pages.map((p) => [p.path, p]));
  // Archived pages are never offered as a current chain step or split template.
  const pagesOf = (paths: string[]) => paths.flatMap((p) => byPath.get(p) ?? [])
    .filter((p) => !isItem(p.meta) || p.meta.status !== 'archived');
  const { flow } = data;
  const canonicalPath = page.path || path;
  const structuralTemplates = meta.type === 'method' ? pagesOf(flow.figuresOf(canonicalPath)) : [];
  const adaptableTemplates = meta.type === 'method'
    ? adaptableTemplateRelations(page.relations ?? [])
    : [];
  const adaptablePages = pagesOf(adaptableTemplates.map((relation) => relation.figure));
  const chainDetail = (target: string) => {
    if (!target.startsWith('templates/')) return '';
    const titles = flow.inputs(target)
      .filter((source) => source.startsWith('interfaces/'))
      .map((source) => byPath.get(source)?.meta.title ?? source);
    return titles.length ? `读取：${titles.join('、')}` : '';
  };

  const [sectionHref, sectionLabel] = SECTION[meta.type] ?? ['#/gallery', '图库'];
  // A recipe's crumb names its source library (linked when registered) and upstream item.
  const recipeSource = meta.type === 'recipe' ? `sources/${meta.source?.id}.md` : '';

  return (
    <article className={item ? 'page with-side' : 'page'}>
      <div className="page-main sheet">
        <p className="crumb">
          <a href={sectionHref}>{sectionLabel}</a>{' '}
          / {meta.type === 'template' ? '绘图模板'
            : meta.type === 'layout' ? figureLabel(meta)
            : meta.type === 'recipe' ? <>
              {data.env.titles.has(recipeSource) ? <a {...pageLink(recipeSource)}>{data.env.titles.get(recipeSource)}</a> : meta.source?.id ?? '来源未记录'}
              {meta.source?.item && ` · ${meta.source.item}`}
            </>
            : pageTypeLabel(meta)}
        </p>
        <div className="page-title-row">
          <div>
            <h1>{meta.title}</h1>
            {meta.type === 'template' && (
              <p className="small muted page-canonical-slug">
                规范标识：<code>{meta.id}</code>
                {meta.style_tier && (
                  <>
                    {' '}
                    <span className={`style-tier-badge tier-${meta.style_tier}`}>
                      {meta.style_tier === 'default' ? '主推默认' : '可切换画风'}
                    </span>
                  </>
                )}
                {meta.journal_style && (
                  <>
                    {' '}
                    <span className="journal-style-pill">{meta.journal_style}</span>
                  </>
                )}
                {!!page.paper_origins?.length && (
                  <>
                    {' '}
                    <span className="cross-paper-badge">跨论文复用示例</span>
                    {' '}
                    <a className="cross-paper-link small" href={paperHref(page.paper_origins[0].workflow_id)}>
                      查看论文 1:1 整图 ↗
                    </a>
                  </>
                )}
              </p>
            )}
          </div>
          <div className="page-title-actions">
            {item && item.type !== 'layout' && (
              <a className="button primary small" href={studioHref(item.id)}>进入操控台</a>
            )}
            {item && <CodeButton meta={item} />}
            {meta.type === 'template' && (
              <button
                type="button"
                className="button ghost danger small"
                onClick={() => setShowDeleteModal(true)}
              >
                删除模版
              </button>
            )}
          </div>
        </div>
        {(page.path !== path || (hub?.requested_id && hub.requested_id !== hub.id)) && (
          <p className="notice small alias-notice" role="status">
            已从旧别名 <code>{hub?.requested_id && hub.requested_id !== hub.id ? hub.requested_id : path}</code> 解析至规范条目{' '}
            <code>{'id' in meta ? meta.id : page.path}</code>（<code>{page.path}</code>）。
          </p>
        )}
        {error && <p className="notice error" role="alert">{error}</p>}

        {meta.type === 'layout' && <LayoutImages page={page} meta={meta} />}
        {meta.type === 'template' && <figure className="viewer"><div className="plate"><FigureImage key={imageOf(meta)} meta={meta} /></div></figure>}
        {meta.type === 'template' && <JournalSkinApplications templateId={meta.id} />}
        {meta.type === 'template' && page.runtime && <details className="method-details template-runtime">
          <summary>运行方式与依赖 <span className={`runtime-mode runtime-${page.runtime.mode}`}>{runtimeModeLabel(page.runtime)}</span> · <span className={`portability portability-${page.runtime.portability.state}`}>{portabilityLabel(page.runtime)}</span></summary>
          <p className="small">必要依赖：{allPackages(page.runtime).join('、') || '未声明'}。复制清单见下；课题使用课题自己的 R 环境，不在这里安装包。</p>
          <p className="small">复制：{page.runtime.files.length ? page.runtime.files.join('、') : '未声明清单'}</p>
          {entryKindLabel(page.runtime) && <p className="small">入口类型：{entryKindLabel(page.runtime)}</p>}
          {!!page.runtime.resources.length && <p className="small">资源：{page.runtime.resources.map((resource) => `${resource.path}（${resource.role}）`).join('、')}</p>}
          {!!conditionFacts(page.runtime).length && <p className="small">运行条件（仅声明）：{conditionFacts(page.runtime).join('；')}</p>}
          {Object.entries(page.runtime.optional_packages).map(([language, packages]) => Object.keys(packages).length > 0 && <p className="small" key={language}>可选 {language}：{Object.entries(packages).map(([name, purpose]) => `${name}（${purpose}）`).join('、')}</p>)}
          {page.runtime.portability.evidence && <p className="small"><a href={wikiFile(`templates/${meta.id}/${page.runtime.portability.evidence}`)} target="_blank" rel="noreferrer">查看独立性证据</a></p>}
          {!!page.runtime.portability.scope && <p className="small muted">{page.runtime.portability.scope}</p>}
          {!!page.runtime.portability.issues?.length && <p className="small error-text">清单问题：{page.runtime.portability.issues.join('；')}</p>}
        </details>}
        {meta.type === 'layout' && <PanelSet meta={meta} pages={pagesOf(meta.templates)} />}

        {meta.type === 'method' && !analysisMethod && !!meta.implementations?.length && <MethodImplementations key={meta.id} meta={meta} implementationStatus={page.implementation_status} />}
        {analysisMethod && (
          <MethodOverview
            key={meta.id}
            purposeHtml={purposeHtml}
            meta={meta}
            implementationStatus={page.implementation_status}
            figures={methodFigures(page.path, data.pages.map((p) => p.path === page.path ? page : p), data.graph, flow)}
            pages={data.pages}
            hiddenSources={data.env.hiddenSources}
            hub={hub}
            nextSteps={nextSteps}
            onOpenStudio={(templateId, templateTitle) => setDrawerTemplate({ id: templateId, title: templateTitle })}
          />
        )}
        {analysisMethod && <details className="method-details"><summary>查看接口结构匹配与完整关联证据</summary>
          <Chain
            title="接口结构匹配"
            hint="结构匹配只看模板是否消费方法声明的输出；仍需另行核对含义、每行单位、量纲与方法前提。"
            self={canonicalPath}
            columns={[
              { label: '分析方法', pages: pagesOf([canonicalPath]) },
              { label: '输出的数据接口', pages: pagesOf(flow.outputs(canonicalPath)) },
              { label: '结构匹配的模板', pages: structuralTemplates,
                empty: adaptableTemplates.length ? '暂无；见下方“语义关联的模板（需适配）”' : '暂无' },
            ]}
            detailOf={chainDetail}
          />
          {adaptableTemplates.length > 0 && (
            <Chain
              title="语义关联的模板（需适配）"
              hint="这些模板的输入接口不在方法声明输出中；需要先按关系中的适配动作准备表，不能当作结构直连。"
              self={canonicalPath}
              columns={[
                { label: '分析方法', pages: pagesOf([canonicalPath]) },
                { label: '输出的数据接口', pages: pagesOf(flow.outputs(canonicalPath)) },
                { label: '语义关联的模板（需适配）', pages: adaptablePages },
              ]}
              detailOf={chainDetail}
            />
          )}
          <RelationList relations={page.relations ?? []} self={canonicalPath} pages={data.pages} />
        </details>}
        {isFigure(meta) && <RelationList relations={page.relations ?? []} self={canonicalPath} pages={data.pages} />}
        {meta.type === 'template' && (
          <details className="method-details template-inputs">
            <summary>数据输入与绑定</summary>
            <p className="small">
              外部数据不必改名为 <code>&lt;接口&gt;.csv</code>：用 <code>render --bindings</code> 显式映射文件与列。
              固定文件名只是标准输入的兼容入口，不是作者的命名要求。
            </p>
            <p className="small muted">
              映射核对表/字段是否存在、必填项和数值是否可解析；不验证单位、粒度或配对关系，也不自动换算 0–1 / 0–100。
              映射报告写入课题输出目录，原表不改。
            </p>
            {page.input_contract?.tables?.length ? page.input_contract.tables.map((table) => (
              <section key={table.key} className="input-definition">
                <h3>表 <code>{table.key}</code>：{table.description} <span className="muted small">{table.required ? '必需' : '可选'}</span></h3>
                <p className="small">标准文件 <code>{table.interface}.csv</code></p>
                <table className="input-columns">
                  <thead><tr><th>内部字段</th><th>类型</th><th>必需</th><th>含义</th></tr></thead>
                  <tbody>{table.columns.map((column) => (
                    <tr key={column.name}><td><code>{column.name}</code></td><td>{column.type}</td><td>{column.required ? '必需' : '可选'}</td><td>{column.description}</td></tr>
                  ))}</tbody>
                </table>
              </section>
            )) : <p className="muted small">当前 template 页未返回输入契约；以“数据要求”节和接口页为准。</p>}
          </details>
        )}
        {meta.type === 'template' && (
          <section className="reuse-note">
            <p>{templateSourceNote(meta, data.pages, data.env.hiddenSources)}</p>
            {!!page.paper_origins?.length && (
              <div className="cross-paper-origin-bar">
                <span className="cross-paper-badge">跨论文复用示例</span>
                <span className="small">
                  提炼自复刻论文：
                  {page.paper_origins.map((origin, idx) => (
                    <span key={origin.workflow_id}>
                      {idx > 0 && ' · '}
                      <a href={paperHref(origin.workflow_id)}>
                        查看论文 1:1 整图（{origin.title}）
                      </a>
                    </span>
                  ))}
                </span>
              </div>
            )}
            <strong>换数据与任意 n 复用</strong>
            <p>n 由实际数据决定，agent 根据课题编排尺寸、标签、配色和间距；原图组数不构成函数上限。</p>
            <p className="small muted">{page.reuse?.sizing_declared
              ? page.reuse.profile === 'unbound' ? '此模板的尺寸策略尚待绑定具体数据表与列，使用前需适配验证。' : '此模板已声明尺寸策略；仍需按实际数据验证图型与排版。'
              : '此历史模板尚未声明新的尺寸策略；使用前需由 agent 按函数化契约适配并验证。'}</p>
            <a href={wikiFile('AGENTS.md')} target="_blank" rel="noreferrer">查看当前知识库维护规则</a>
          </section>
        )}
        {meta.type === 'template' && (
          <Chain
            title="接口结构匹配"
            hint="已声明的接口说明表结构；这种匹配不代表方法与图的科学含义、单位及前提已核实。"
            self={canonicalPath}
            columns={[
              { label: '结构匹配的分析方法', pages: pagesOf(flow.methodsFor(canonicalPath)) },
              { label: '读取的数据接口', pages: pagesOf(flow.inputs(canonicalPath)) },
              { label: '这张图', pages: pagesOf([canonicalPath]) },
            ]}
            detailOf={chainDetail}
          />
        )}
        {meta.type === 'interface' && (
          <Chain
            title="谁写它，谁读它"
            hint={`标准输入文件名为 ${meta.slug}.csv（内部执行约定；外部列可用 render --bindings 映射）。接口结构匹配仍需核对当前课题的含义、单位和前提。`}
            self={canonicalPath}
            columns={[
              { label: '产出方法', pages: pagesOf(flow.inputs(canonicalPath)) },
              { label: '数据接口', pages: pagesOf([canonicalPath]) },
              { label: '读取它的图与方法', pages: pagesOf(flow.outputs(canonicalPath)) },
            ]}
          />
        )}

        <div className="prose" dangerouslySetInnerHTML={{ __html: html }} />

      </div>

      {item && (
        <aside className="page-side sheet">
          <ItemActions meta={item} workflow={page.workflow} run={run} busy={busy} onDeleted={async () => { await data.reload(); location.hash = '#/queue'; }} />
          {/* Keys remount the editors when the saved value changes; prefixed so two empty values never collide. */}
          <TagsEditor key={`tags:${item.tags.join('|')}`} meta={item} run={run} busy={busy} />
          <NoteEditor key={`note:${userBlock(page.body)}`} meta={item} note={userBlock(page.body)} run={run} busy={busy} />
          {item.type === 'method' && <MethodSource meta={item} />}
          {page.gallery && (
            <div className="panel small">
              <h3>来源</h3>
              <dl className="facts">
                <dt>帖子</dt>
                <dd>{safeUrl(page.gallery.post.url) ? <a href={safeUrl(page.gallery.post.url)!} target="_blank" rel="noreferrer">{page.gallery.post.title ?? page.gallery.post.url}</a> : page.gallery.post.title ?? page.gallery.post.url ?? '—'}</dd>
                <dt>数据</dt>
                <dd>{page.gallery.data_provenance}</dd>
                <dt>代码</dt>
                <dd>{page.gallery.code_provenance}</dd>
                <dt>画廊版本</dt>
                <dd>v{page.gallery.version}</dd>
              </dl>
            </div>
          )}
          <Backlinks page={{ ...page, backlinks: page.backlinks.filter((b) => data.env.titles.has(b.path)) }} pages={data.pages} />
        </aside>
      )}
      {!item && (
        <aside className="page-side sheet">
          <Backlinks page={{ ...page, backlinks: page.backlinks.filter((b) => data.env.titles.has(b.path)) }} pages={data.pages} />
        </aside>
      )}
      {drawerTemplate && (
        <InlineStudioDrawer
          templateId={drawerTemplate.id}
          templateTitle={drawerTemplate.title}
          data={data}
          onClose={() => setDrawerTemplate(null)}
        />
      )}
      {showDeleteModal && meta.type === 'template' && (
        <DeleteTemplateModal
          templateId={meta.id}
          templateTitle={meta.title}
          templatePath={canonicalPath}
          onClose={() => setShowDeleteModal(false)}
          onDeleted={() => {
            setShowDeleteModal(false);
            data.removePageLocally?.(canonicalPath);
            location.hash = '#/gallery';
          }}
        />
      )}
    </article>
  );
}

function Backlinks({ page, pages }: { page: PageDetail; pages: PageSummary[] }) {
  return (
    <div className="panel small">
      <h3>反向链接</h3>
      {page.backlinks.length === 0 ? (
        <p className="muted">暂无</p>
      ) : (
        <ul className="links">
          {page.backlinks.map((b) => (
            <li key={b.path}>
              <TypeMark type={b.type} />
              <a {...pageLink(b.path)} title={pageTypeLabel(pages.find((p) => p.path === b.path)?.meta, b.type)}>{b.title}</a>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The single-figure templates a layout was split into, with the panel letters each one draws. */
function PanelSet({ meta, pages }: { meta: LayoutMeta; pages: PageSummary[] }) {
  if (pages.length === 0) return null;
  return (
    <section className="panel-set">
      <h2>拆成的单图模板</h2>
      <div className="panel-set-grid">
        {pages.map((p) => (
          <a key={p.path} className="panel-set-item" {...pageLink(p.path)}>
            <span className="plate">
              <FigureImage key={imageOf(p.meta)} meta={p.meta} />
            </span>
            <span className="letters">{(meta.template_panels[p.path.replace(/^templates\/|\.md$/g, '')] ?? []).join(' · ')}</span>
            <span>{p.meta.title}</span>
          </a>
        ))}
      </div>
    </section>
  );
}

