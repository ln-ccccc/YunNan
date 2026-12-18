// 项目导入目录（incoming/）里影像文件的业务化说明：登记表单上传或选择文件后给用户看的信息。
//
// 背景（2026-12-01 使用人视角审视）：登记影像要求用户先把文件拷到服务器目录、再手填
// incoming/xxx.tif 这样的路径，业务人员不找 IT 走不下去；而且上传时看不出影像清不清晰，
//直到编辑时才发现底图发虚。这里把服务器返回的文件基本信息翻译成用户能判断的几句话。

const IMAGERY_EXTENSIONS = new Set(['tif', 'tiff', 'img', 'jp2']);
// 3857 下每像素地面米数随纬度变化；按影像中心纬度换算
const MERCATOR_RADIUS = 6378137.0;
// 清晰度分档（米/像素）：≤1.5 适合判读，≤3 偏软，>3 编辑时明显发虚
const SHARP_MAX_M = 1.5;
const MEDIUM_MAX_M = 3;

export function fileExtension(name) {
  const match = String(name || '').toLowerCase().match(/\.([a-z0-9]+)$/);
  return match ? match[1] : '';
}

export function isImageryCandidate(item) {
  return item?.type === 'raster' && IMAGERY_EXTENSIONS.has(fileExtension(item.filename || item.candidate));
}

// 文件名里只有一个年份时用它做默认年份（如 矿区424_2022.tif → 2022）；出现多个或没有就不猜
export function yearFromFilename(name) {
  const years = [...new Set(String(name || '').match(/(?:19|20)\d{2}/g) || [])];
  return years.length === 1 ? Number(years[0]) : null;
}

function validBounds(bounds) {
  return Array.isArray(bounds) && bounds.length === 4 && bounds.every((value) => Number.isFinite(Number(value)));
}

function isGeographic(bounds, crs) {
  const text = String(crs || '');
  if (/4326|WGS ?84/i.test(text) && !/Pseudo|Mercator|3857/i.test(text)) return true;
  const [west, south, east, north] = bounds.map(Number);
  return Math.abs(west) <= 180 && Math.abs(east) <= 180 && Math.abs(south) <= 90 && Math.abs(north) <= 90 && west !== east;
}

function isWebMercator(bounds, crs) {
  const text = String(crs || '');
  if (/Pseudo|Mercator|3857/i.test(text)) return true;
  const [west, south] = bounds.map(Number);
  return Math.abs(west) > 180 || Math.abs(south) > 90;
}

// 影像的地面分辨率（米/像素，取横纵几何平均）；信息不足时返回 null
export function groundResolutionM(item) {
  const bounds = item?.bounds;
  const width = Number(item?.width);
  const height = Number(item?.height);
  if (!validBounds(bounds) || !(width > 0) || !(height > 0)) return null;
  const [west, south, east, north] = bounds.map(Number);
  if (east <= west || north <= south) return null;
  let dx;
  let dy;
  if (isGeographic(bounds, item?.crs)) {
    const latitude = (south + north) / 2;
    const scale = Math.cos((latitude * Math.PI) / 180);
    dx = ((east - west) * 111320 * scale) / width;
    dy = ((north - south) * 110574) / height;
  } else if (isWebMercator(bounds, item?.crs)) {
    // 3857 的 y 反算纬度，再按 cos(纬度) 换成地面真米
    const y = (south + north) / 2;
    const latitude = Math.atan(Math.sinh(y / MERCATOR_RADIUS)) * (180 / Math.PI);
    const scale = Math.cos((latitude * Math.PI) / 180);
    dx = ((east - west) * scale) / width;
    dy = ((north - south) * scale) / height;
  } else {
    // 其余投影坐标系（如 UTM）单位本身就是米
    dx = (east - west) / width;
    dy = (north - south) / height;
  }
  const resolution = Math.sqrt(dx * dy);
  return Number.isFinite(resolution) && resolution > 0 ? Math.round(resolution * 100) / 100 : null;
}

export function resolutionLevel(resolutionM) {
  if (!Number.isFinite(resolutionM)) return 'unknown';
  if (resolutionM <= SHARP_MAX_M) return 'sharp';
  if (resolutionM <= MEDIUM_MAX_M) return 'medium';
  return 'coarse';
}

export function resolutionNote(level) {
  if (level === 'sharp') return '清晰度足够，适合解译和编辑判读';
  if (level === 'medium') return '清晰度中等，编辑时边界会偏软';
  if (level === 'coarse') return '清晰度偏粗：解译和编辑时底图会明显发虚，建议改用约 1 米/像素以内的影像';
  return '未能识别影像的地面分辨率';
}

export function formatBytes(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value < 0) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let index = 0;
  let size = value;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  return `${size >= 100 || index === 0 ? Math.round(size) : size.toFixed(1)} ${units[index]}`;
}

// 导入目录里一个影像文件给用户看的完整说明
export function describeIncomingImagery(item) {
  const resolutionM = groundResolutionM(item);
  const level = resolutionLevel(resolutionM);
  return {
    resolutionM,
    level,
    note: resolutionNote(level),
    sizeText: formatBytes(item?.size_bytes),
    pixelText: item?.width && item?.height ? `${item.width}×${item.height} 像素` : '',
    coverageText: item?.intersects_mines
      ? '覆盖本项目矿山范围'
      : '与本项目矿山范围不相交：登记后无法用于解译，请确认是否选错了文件',
    coverageOk: Boolean(item?.intersects_mines),
  };
}
