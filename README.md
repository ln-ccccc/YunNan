# WebGIS

面向遥感影像分析与矢量编辑的 WebGIS 项目。支持离线地图、空间查询、多期光谱分析、地物分类和成果导出。

**Vue 3 · Leaflet · Node.js · Flask · GDAL**

> 以下截图来自浏览器中的实际界面。地形、坐标、图斑和统计序列均为合成示例，不代表真实地点或观测结果。

## 地图查询与空间统计

在同一视图中浏览离线瓦片、筛选矢量要素并查看区域统计。图中用两种颜色区分 72 个样本的状态。输入编号即可定位单个要素，切换项目后返回时保留本次登录期间的筛选和选中状态。

![浅色地图界面，展示合成地形、矢量边界、筛选器和状态分布](docs/images/readme/webmap.png)

## 多期光谱分析

选中要素后，可在 NDVI、NDBI、NDWI 和 NDSI 之间切换。下图展示同一样本连续九年的植被指数。曲线保留了局部回落，便于对照整体趋势和逐年变化。

![深色分析界面，展示九期 NDVI 曲线、均值与趋势](docs/images/readme/webtrend.png)

## 从影像到矢量成果

| 环节 | 功能 |
| --- | --- |
| 空间数据准备 | 导入 KML、KMZ 或 GeoJSON，映射属性字段，切片并切换离线底图 |
| 影像处理 | 按手绘范围或已有边界裁剪影像，按像素或面积分块 |
| 地物分类 | 选择影像并提交后台任务，查看进度与分类结果 |
| 图斑编辑 | 复核类别与几何边界，保存为新修订，保留自动分类基线 |
| 成果交付 | 导出 GeoJSON、SHP、DXF、CSV 或 XLSX，核对来源版本与校验信息 |

## 代码结构

| 目录 | 职责 |
| --- | --- |
| `miner/` | Vue 3 工作台、Leaflet 地图与 Express 同源代理 |
| `frontend/` | GeoView 遥感解译与矢量编辑界面 |
| `backend/` | Flask API、空间处理、任务调度与成果管理 |
| `tests/fixtures/` | 接口契约样例 |
| `docker/` | 容器启动及离线构建脚本 |

## 本地验证

在仓库根目录打开 PowerShell，分别进入 Miner 和 GeoView 运行测试与构建。首次安装依赖时在对应目录执行 `npm ci`。

```powershell
Push-Location miner
node --test
npm run build
Pop-Location

Push-Location frontend
node --test
npm run build
Pop-Location
```

上述命令仅验证前端。运行完整服务还需要 Python 3.10、GDAL、后端配置及相应的数据资源。模型权重、原始影像、运行数据和密钥应在本地单独配置。
