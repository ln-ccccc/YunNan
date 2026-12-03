import { buildGeoViewEditorUrl } from '../navigation/geoviewNavigation.js';

const choices = {
  status: ['all', 'ready', 'ready_empty', 'vector_failed'],
  effectiveness: ['current', 'all', 'superseded'],
  sort: ['year_desc', 'year_asc'],
};

export function normalizeEditingState(value = {}) {
  const project = Number(value.projectId);
  const page = Number(value.page);
  const scroll = Number(value.scrollTop);
  return {
    projectId: Number.isSafeInteger(project) && project > 0 ? project : null,
    query: typeof value.query === 'string' ? value.query.slice(0, 100) : '',
    year: typeof value.year === 'string' ? value.year.slice(0, 20) : '',
    status: choices.status.includes(value.status) ? value.status : 'all',
    effectiveness: choices.effectiveness.includes(value.effectiveness) ? value.effectiveness : 'current',
    sort: choices.sort.includes(value.sort) ? value.sort : 'year_desc',
    page: Number.isSafeInteger(page) && page > 0 ? page : 1,
    scrollTop: Number.isFinite(scroll) && scroll >= 0 ? scroll : 0,
  };
}

export function filterEditingResults(rows, options = {}) {
  const state = normalizeEditingState(options);
  const query = state.query.trim().toLocaleLowerCase();
  const year = state.year.trim();
  const filtered = rows.filter((row) => {
    if (query && !`${row.mineName ?? ''} ${row.fid ?? ''}`.toLocaleLowerCase().includes(query)) return false;
    if (year && !String(row.year ?? '').includes(year)) return false;
    if (state.status !== 'all' && row.vectorStatus !== state.status) return false;
    if (state.effectiveness === 'current' && row.effective === false) return false;
    if (state.effectiveness === 'superseded' && row.effective !== false) return false;
    return true;
  });
  return filtered.sort((a, b) => {
    const aYear = Number(a.year) || 0;
    const bYear = Number(b.year) || 0;
    const order = state.sort === 'year_asc' ? aYear - bYear : bYear - aYear;
    return order || (Number(b.resultId) || 0) - (Number(a.resultId) || 0);
  });
}

export function editingEditorUrl(base, location, projectId, resultId) {
  const url = new URL(buildGeoViewEditorUrl(base, location, projectId, resultId));
  url.searchParams.set('source', 'editing');
  return url.toString();
}
