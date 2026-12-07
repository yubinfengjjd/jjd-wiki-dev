import { useDeferredValue, useEffect, useMemo, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { LANGUAGE, PlateCard } from '../components';
import { LayoutMeta, PageSummary, TemplateMeta } from '../api';
import type { AppData } from '../App';
import { DeleteTemplateModal } from '../DeleteTemplateModal';
import { FigureShelf, galleryEntries, galleryInventory, groupByOutputSlot, matchesFigureQuery, stylePillLabel, templateSourceNote } from '../figureModels';
import { matchesMethodQuery, plottingCodePages } from '../methods';
import { MethodCodeCard } from './MethodCodeCard';
import { craftOf, InspectorTarget, TemplateInspectorDrawer } from './TemplateInspectorDrawer';

interface Filters {
  q: string;
  tier: TierFilter;
  method: string;
  chart: string;
  language: string;
  paperFilter: string;
}

type TierFilter = '' | 'gold' | 'base' | 'default';
type Shelf = FigureShelf | 'code';
type FigureMeta = LayoutMeta | TemplateMeta;
type ViewMode = 'slot' | 'flat';
type GalleryItem = PageSummary<FigureMeta> & { sourceLinks?: { path: string; title: string }[] };

const EMPTY: Filters = { q: '', tier: '', method: '', chart: '', language: '', paperFilter: 'all' };
const FLAT_PAGE_SIZE = 24;
const SLOT_PAGE_SIZE = 24;

const TIER_PILLS: [TierFilter, string][] = [
  ['', '全部'],
  ['gold', '★ 铁律 7 Gold'],
  ['base', '基础底座'],
  ['default', '槽位默认'],
];

const TIER_SPRING = { type: 'spring', stiffness: 440, damping: 34, mass: 0.75 } as const;

function styleTierOf(item: GalleryItem) {
  return item.style_tier ?? (item.meta.type === 'template' ? item.meta.style_tier : undefined);
}

function matches(item: GalleryItem, f: Filters, query: string, pages: AppData['pages']): boolean {
  const meta = item.meta;
  if (f.tier === 'gold' && craftOf(item) !== 'gold') return false;
  if (f.tier === 'base' && craftOf(item) === 'gold') return false;
  if (f.tier === 'default' && styleTierOf(item) !== 'default') return false;
  if (f.method && (meta.type !== 'template' || meta.primary_method !== f.method)) return false;
  if (f.chart && !(meta.chart_types ?? []).includes(f.chart)) return false;
  if (f.language && (!('language' in meta) || meta.language !== f.language)) return false;
  if (!query) return true;
  return matchesFigureQuery(meta, query, pages);
}

export function matchesPaperOrigin(page: PageSummary, paperFilter: string): boolean {
  return paperFilter === 'all' || !!page.paper_origins?.some((origin) => origin.workflow_id === paperFilter);
}

const uniq = (values: string[]) => [...new Set(values)].sort();

export function Gallery({ data }: { data: AppData }) {
  const [f, setF] = useState<Filters>(EMPTY);
  const [shelf, setShelf] = useState<Shelf>('single');
  const [viewMode, setViewMode] = useState<ViewMode>('slot');
  const [flatLimit, setFlatLimit] = useState(FLAT_PAGE_SIZE);
  const [slotLimit, setSlotLimit] = useState(SLOT_PAGE_SIZE);
  const [selectedBySlot, setSelectedBySlot] = useState<Record<string, string>>({});
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; title: string; path: string } | null>(null);
  const [deleteNotice, setDeleteNotice] = useState('');
  const [inspectTarget, setInspectTarget] = useState<InspectorTarget | null>(null);

  const deferredQuery = useDeferredValue(f.q);

  const inventory = useMemo(
    () => galleryInventory(data.pages, data.env.hiddenSources),
    [data.pages, data.env.hiddenSources],
  );
  const entries = useMemo(() => galleryEntries(data.pages), [data.pages]);
  const codePages = useMemo(() => plottingCodePages(data.pages), [data.pages]);
  const { paperFilter } = f;
  const templateView = paperFilter !== 'all';
  const templates = shelf === 'code' ? [] : entries[templateView ? 'template' : 'single'];
  const resultLabel = templateView ? '可调用模版' : '图样';
  const paperOrigins = useMemo(
    () => new Map(entries.template.flatMap((page) =>
      (page.paper_origins ?? []).map((origin) => [origin.workflow_id, origin.title] as const),
    )),
    [entries.template],
  );

  const shown = useMemo(
    () => (templates as GalleryItem[]).filter((t) => matchesPaperOrigin(t, paperFilter) && matches(t, f, deferredQuery, data.pages)),
    [templates, paperFilter, f, deferredQuery, data.pages],
  );

  const slotGroups = useMemo(() => groupByOutputSlot(shown), [shown]);

  useEffect(() => {
    setFlatLimit(FLAT_PAGE_SIZE);
    setSlotLimit(SLOT_PAGE_SIZE);
  }, [shelf, viewMode, f.tier, f.method, f.chart, f.language, paperFilter, deferredQuery]);

  const set = <K extends keyof Filters>(key: K, value: Filters[K]) => setF({ ...f, [key]: value });
  const pickTier = (tier: TierFilter) => {
    setShelf('single');
    setF({ ...f, tier });
  };
  const pickCodeShelf = () => setShelf('code');
  const hasFilters = Boolean(f.q || f.tier || f.method || f.chart || f.language || paperFilter !== 'all');

  const methodsList = useMemo(
    () => uniq(templates.flatMap((t) => (t.meta.type === 'template' && t.meta.primary_method ? [t.meta.primary_method] : []))),
    [templates],
  );
  const chartsList = useMemo(() => uniq(templates.flatMap((t) => t.meta.chart_types ?? [])), [templates]);
  const langsList = useMemo(() => uniq(templates.flatMap((t) => ('language' in t.meta && t.meta.language ? [t.meta.language] : []))), [templates]);

  const flatShown = viewMode === 'flat' ? shown.slice(0, flatLimit) : shown;
  const remainingFlat = Math.max(0, shown.length - flatShown.length);
  const slotShown = slotGroups.slice(0, slotLimit);
  const remainingSlots = Math.max(0, slotGroups.length - slotShown.length);
  const codeShown = useMemo(
    () => codePages.filter((p) => matchesMethodQuery(p.meta, deferredQuery)),
    [codePages, deferredQuery],
  );

  const requestDelete = (meta: TemplateMeta, path: string) => {
    setInspectTarget(null);
    setDeleteNotice('');
    setDeleteTarget({ id: meta.id, title: meta.title, path });
  };

  const craftBadges = (item: GalleryItem) => {
    const craft = craftOf(item);
    const slugs = (item.interfaces ?? (item.meta.type === 'template' ? item.meta.interfaces : undefined) ?? []).slice(0, 2);
    const skinCount = item.paper_origins?.length ?? 0;
    return (
      <>
        {craft === 'gold' && <span className="ed-craft-badge gold">★ GOLD</span>}
        {styleTierOf(item) === 'default' && <span className="ed-craft-badge tier">默认</span>}
        {item.meta.type === 'template' && <span className="ed-demo-preview-badge">演示数据验证图</span>}
        {item.meta.type === 'template' && skinCount > 0 && <span className="ed-skin-count-badge">{skinCount} 篇顶刊皮肤</span>}
        {slugs.map((slug) => (
          <span key={slug} className="ed-iface-pill" onClick={(e) => e.stopPropagation()}>{slug}</span>
        ))}
      </>
    );
  };

  const cardProps = (item: GalleryItem) => ({
    onInspect: () => setInspectTarget({
      path: item.path,
      meta: item.meta,
      sourceLinks: item.sourceLinks,
      paperOrigins: item.paper_origins,
      interfaces: item.interfaces ?? (item.meta.type === 'template' ? item.meta.interfaces : undefined),
    }),
    pulse: data.recentPaths?.has(item.path) ?? false,
    thumbWidth: 360,
    badges: craftBadges(item),
  });

  return (
    <section className="ed-view ed-gallery" aria-label="精品图库">
      <header className="ed-header">
        <div>
          <h1>精品图库</h1>
          <p className="ed-header-note">
            已收录 <strong>{inventory.templates}</strong> 个可调参模版与 <strong>{inventory.styles}</strong> 种图样 · 点选图板即时检视接口契约与套用命令
          </p>
        </div>
        <div className="ed-header-actions">
          <a className="ed-btn primary" href="#/studio">打开作图工作台 →</a>
        </div>
      </header>

      {deleteNotice && (
        <p className="notice success" role="status">
          {deleteNotice}{' '}
          <button type="button" className="ghost small" onClick={() => setDeleteNotice('')}>关闭</button>
        </p>
      )}

      {/* Single-row editorial filter bar */}
      <div className="ed-card ed-filter-bar" role="toolbar" aria-label="图库筛选">
        <div role="tablist" aria-label="模版等级" style={{ display: 'inline-flex', gap: 2 }}>
          {TIER_PILLS.map(([key, label]) => {
            const active = shelf !== 'code' && f.tier === key;
            return (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={active}
                className={`ed-seg${active ? ' active' : ''}${key === 'gold' ? ' gold' : ''}`}
                onClick={() => pickTier(key)}
              >
                {active && <motion.span className="ed-seg-pill" layoutId="ed-gallery-tier" transition={TIER_SPRING} />}
                {label}
              </button>
            );
          })}
        </div>

        <span className="ed-filter-sep" aria-hidden="true" />

        {shelf !== 'code' && (
          <>
            {methodsList.length > 0 && (
              <select className="ed-select" aria-label="分析方法" value={f.method} onChange={(e) => set('method', e.target.value)}>
                <option value="">全部方法 ({methodsList.length})</option>
                {methodsList.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            )}
            {chartsList.length > 0 && (
              <select className="ed-select" aria-label="图表类型" value={f.chart} onChange={(e) => set('chart', e.target.value)}>
                <option value="">全部图型 ({chartsList.length})</option>
                {chartsList.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            )}
            {langsList.length > 0 && (
              <select className="ed-select" aria-label="开发语言" value={f.language} onChange={(e) => set('language', e.target.value)}>
                <option value="">全部语言</option>
                {langsList.map((lang) => <option key={lang} value={lang}>{LANGUAGE[lang] ?? lang}</option>)}
              </select>
            )}
            {paperOrigins.size > 0 && (
              <select className="ed-select" aria-label="论文来源" value={paperFilter} onChange={(e) => set('paperFilter', e.target.value)}>
                <option value="all">全部论文</option>
                {[...paperOrigins].map(([id, title]) => <option key={id} value={id}>{title || id}</option>)}
              </select>
            )}
            {hasFilters && (
              <button type="button" className="ed-seg" onClick={() => setF(EMPTY)}>清空筛选</button>
            )}
            <span className="ed-filter-sep" aria-hidden="true" />
          </>
        )}

        {shelf !== 'code' && (
          <div role="group" aria-label="图库视图切换" style={{ display: 'inline-flex', gap: 2 }}>
            <button
              type="button"
              className={`ed-seg${viewMode === 'slot' ? ' active' : ''}`}
              aria-pressed={viewMode === 'slot'}
              onClick={() => setViewMode('slot')}
            >
              {viewMode === 'slot' && <motion.span className="ed-seg-pill" layoutId="ed-gallery-view" transition={TIER_SPRING} />}
              按输出槽位分组
            </button>
            <button
              type="button"
              className={`ed-seg${viewMode === 'flat' ? ' active' : ''}`}
              aria-pressed={viewMode === 'flat'}
              onClick={() => setViewMode('flat')}
            >
              {viewMode === 'flat' && <motion.span className="ed-seg-pill" layoutId="ed-gallery-view" transition={TIER_SPRING} />}
              平铺全部
            </button>
          </div>
        )}

        {codePages.length > 0 && (
          <button
            type="button"
            className={`ed-seg${shelf === 'code' ? ' active' : ''}`}
            aria-pressed={shelf === 'code'}
            onClick={pickCodeShelf}
          >
            {shelf === 'code' && <motion.span className="ed-seg-pill" layoutId="ed-gallery-shelf" transition={TIER_SPRING} />}
            绘图代码 ({codePages.length})
          </button>
        )}

        <input
          className="ed-search"
          type="search"
          placeholder="搜索标题、基因、图型、R/Python…"
          aria-label="搜索图库"
          value={f.q}
          onChange={(e) => set('q', e.target.value)}
        />

        <span className="ed-result-count" role="status">
          {shelf === 'code' ? (
            <>共 <strong>{codeShown.length}</strong> 条绘图代码</>
          ) : viewMode === 'slot' ? (
            <>共 <strong>{slotGroups.length}</strong> 个输出槽位（覆盖 {shown.length} / {templates.length} 个{resultLabel}）</>
          ) : (
            <>当前显示 <strong>{flatShown.length}</strong> / {shown.length} 个{resultLabel}</>
          )}
        </span>
      </div>

      {shelf === 'code' ? (
        codeShown.length ? (
          <div className="source-grid">{codeShown.map((page) => <MethodCodeCard key={page.path} page={page} pages={data.pages} />)}</div>
        ) : (
          <p className="notice">没有匹配的绘图代码。可清空关键词，或到方法库浏览。</p>
        )
      ) : shown.length === 0 ? (
        <p className="notice">
          {templates.length > 0 ? '没有符合当前筛选条件的图样，点击「清空筛选」试试。' : '本栏尚无图样。'}
        </p>
      ) : viewMode === 'slot' ? (
        <>
          <div className="ed-plate-grid">
            {slotShown.map((group, i) => {
            const selectedPath = selectedBySlot[group.slotKey];
            const active = group.items.find((it) => it.path === selectedPath) ?? group.defaultItem;
            const siblingSubjects = group.items.map((it) => ({
              id: it.meta.id,
              title: it.meta.title,
              style_tier: it.meta.type === 'template' ? it.meta.style_tier : undefined,
              journal_style: it.meta.type === 'template' ? it.meta.journal_style : undefined,
            }));
            const switcher = group.items.length > 1 ? (
              <div className="slot-style-switcher" role="group" aria-label={`切换 ${group.primaryChart} 期刊画风`}>
                <span className="slot-switcher-label">画风 ({group.items.length})</span>
                <div className="slot-switcher-pills">
                  {group.items.map((variant, idx) => {
                    const isSelected = variant.path === active.path;
                    return (
                      <button
                        key={variant.path}
                        type="button"
                        className={isSelected ? 'slot-pill active' : 'slot-pill'}
                        aria-pressed={isSelected}
                        onClick={(e) => {
                          e.stopPropagation();
                          setSelectedBySlot((prev) => ({ ...prev, [group.slotKey]: variant.path }));
                        }}
                        title={`${variant.meta.title} (${variant.meta.id})`}
                      >
                        {stylePillLabel(siblingSubjects[idx], siblingSubjects)}
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : undefined;
            return (
              <PlateCard
                key={group.slotKey}
                path={active.path}
                meta={active.meta}
                number={i + 1}
                sourceLinks={active.sourceLinks}
                asStyle
                paperOrigins={active.paper_origins}
                note={active.meta.type === 'template' ? templateSourceNote(active.meta, data.pages, data.env.hiddenSources) : undefined}
                styleCount={group.items.length > 1 ? group.items.length : undefined}
                slotSwitcher={switcher}
                onRequestDelete={requestDelete}
                {...cardProps(active as GalleryItem)}
              />
            );
          })}
          </div>
          {remainingSlots > 0 && (
            <div className="gallery-load-more">
              <button type="button" className="ed-btn" onClick={() => setSlotLimit((prev) => prev + SLOT_PAGE_SIZE)}>
                加载更多槽位（剩余 {remainingSlots} 个）
              </button>
            </div>
          )}
        </>
      ) : (
        <>
          <div className="ed-plate-grid">
            {flatShown.map((t, i) => (
              <PlateCard
                key={t.path}
                path={t.path}
                meta={t.meta}
                number={i + 1}
                sourceLinks={t.sourceLinks}
                asStyle
                paperOrigins={t.paper_origins}
                note={t.meta.type === 'template' ? templateSourceNote(t.meta, data.pages, data.env.hiddenSources) : undefined}
                onRequestDelete={requestDelete}
                {...cardProps(t)}
              />
            ))}
          </div>
          {remainingFlat > 0 && (
            <div className="gallery-load-more">
              <button type="button" className="ed-btn" onClick={() => setFlatLimit((prev) => prev + FLAT_PAGE_SIZE)}>
                加载更多（剩余 {remainingFlat} 个）
              </button>
            </div>
          )}
        </>
      )}

      <AnimatePresence>
        {inspectTarget && (
          <TemplateInspectorDrawer
            target={inspectTarget}
            onClose={() => setInspectTarget(null)}
            onRequestDelete={requestDelete}
          />
        )}
      </AnimatePresence>

      {deleteTarget && (
        <DeleteTemplateModal
          templateId={deleteTarget.id}
          templateTitle={deleteTarget.title}
          templatePath={deleteTarget.path}
          onClose={() => setDeleteTarget(null)}
          onDeleted={(result) => {
            const target = deleteTarget;
            setDeleteTarget(null);
            data.removePageLocally?.(target.path);
            setDeleteNotice(`已安全删除模版「${target.title}」（审计记录：${result.audit}）。`);
          }}
        />
      )}
    </section>
  );
}

export function PlottingCodeShelf({ data, query = '' }: { data: AppData; query?: string }) {
  const pages = plottingCodePages(data.pages).filter((p) => matchesMethodQuery(p.meta, query));
  return pages.length ? (
    <div className="source-grid">{pages.map((page) => <MethodCodeCard key={page.path} page={page} pages={data.pages} />)}</div>
  ) : (
    <p className="notice">没有匹配的绘图代码。可清空关键词，或到方法库浏览。</p>
  );
}
