// 主控台路由表（M1 2026-09-22）：左导航七模块的 hash 路由。
// 仅 #/map/:id 带参数；未实现模块指向占位视图（M5.4 起七大模块全部转正）。
export const VIEW_HASH = {
  projects: '#/projects',
  imagery: '#/imagery',
  interpretation: '#/interpretation',
  editing: '#/editing',
  data: '#/data',
  search: '#/search',
  settings: '#/settings',
};

// 左侧导航项（顺序即展示顺序）：key 必须与 resolveViewFromHash 的返回值一致
export const NAV_ITEMS = [
  { key: 'projects', label: '项目工作台', hash: VIEW_HASH.projects, implemented: true },
  { key: 'imagery', label: '影像管理', hash: VIEW_HASH.imagery, implemented: true },
  { key: 'interpretation', label: '智能解译', hash: VIEW_HASH.interpretation, implemented: true },
  { key: 'editing', label: '图斑编辑', hash: VIEW_HASH.editing, implemented: true },
  { key: 'data', label: '数据管理', hash: VIEW_HASH.data, implemented: true },
  { key: 'search', label: '查询搜索', hash: VIEW_HASH.search, implemented: true },
  { key: 'settings', label: '系统设置', hash: VIEW_HASH.settings, implemented: true },
];

// 侧栏布局（2026-10-26 收敛）：主入口只保留三项，其余模块收进"更多工具"折叠组。
// 矿山地图无静态 hash：动态 #/map/:id（无最近项目时回落项目工作台），由 App.vue 专属处理。
// 2026-12-01：第三项由 GeoView 外链「解译平台」改为本系统的「智能解译」页——外链指向的是
// GeoView 的旧上传流程（脱离项目上下文、满页技术术语），与项目工作台里的登记/解译是两套入口。
export const PRIMARY_NAV_ITEMS = [
  NAV_ITEMS.find((item) => item.key === 'projects'),
  { key: 'map', label: '矿山地图', implemented: true },
  NAV_ITEMS.find((item) => item.key === 'interpretation'),
];

export const TOOL_NAV_ITEMS = [
  'imagery',
  'editing',
  'data',
  'search',
  'settings',
].map((key) => NAV_ITEMS.find((item) => item.key === key));

const STATIC_VIEWS = new Set(Object.keys(VIEW_HASH));

export function resolveViewFromHash(hashValue) {
  if (parseProjectIdFromHash(hashValue) !== null) return 'map';
  const match = String(hashValue || '').match(/^#\/([a-z]+)$/);
  if (match && STATIC_VIEWS.has(match[1])) return match[1];
  return 'projects';
}

export function parseProjectIdFromHash(hashValue) {
  const match = String(hashValue || '').match(/^#\/map\/(\d+)$/);
  if (!match) return null;
  const value = Number(match[1]);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

export function buildMapHash(projectId) {
  const value = Number(projectId);
  if (!Number.isSafeInteger(value) || value <= 0) {
    throw new Error('打开地图必须指定有效项目 ID');
  }
  return `#/map/${value}`;
}
