'use strict';
// 浏览器只连接本机静态服务器，API 使用受限合成 fixture。
const assert = require('node:assert/strict');
const path = require('node:path');
const express = require(process.env.EXPRESS_PACKAGE || 'express');
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const app = express();
app.use(express.static(path.resolve(__dirname, '../../frontend/dist'), {dotfiles:'allow'}));
app.use((_req, res) => res.sendFile(path.resolve(__dirname, '../../frontend/dist/index.html'), {dotfiles:'allow'}));
const classes = ['草地','林地','建筑'].map((name, class_code) => ({class_code,class_name_zh:name,class_name:String(class_code)}));
const feature = {type:'Feature',id:'draw-1',properties:{feature_id:'auto-142-1',class_code:1},geometry:{type:'Polygon',coordinates:[[[102.70,25.05],[102.72,25.05],[102.72,25.07],[102.70,25.07],[102.70,25.05]]]}};
const overlaps = [{feature_ids:['auto-142-1','auto-142-2'],candidate_feature_indices:[0,null],class_codes:[1,2],relation:'different_class',status:'changed',area_m2:5,added_area_m2:2,removed_area_m2:1,bounds:[102.70,25.05,102.71,25.06],added_bounds:[102.70,25.05,102.71,25.06],removed_bounds:[102.71,25.06,102.72,25.07]}];
(async()=>{
  const server=await new Promise(resolve=>{const s=app.listen(0,'127.0.0.1',()=>resolve(s));});
  const base=`http://127.0.0.1:${server.address().port}`;
  let browser, saved = null, checks = 0;
  try {
    browser=await chromium.launch({channel:'msedge',headless:true});
    const ctx=await browser.newContext({viewport:{width:1366,height:768}});
    await ctx.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url());
      if(u.origin===base)return route.continue();
      if(u.origin!=='http://127.0.0.1:25008'&&u.origin!=='http://localhost:25008')return route.abort('blockedbyclient');
      const headers={'Access-Control-Allow-Origin':base,'Access-Control-Allow-Credentials':'true','Access-Control-Allow-Headers':'content-type','Access-Control-Allow-Methods':'GET, POST, OPTIONS'};
      if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});
      let data;
      if(u.pathname==='/api/auth/session')data={authenticated:true,username:'fixture'};
      else if(u.pathname.endsWith('/classification-results/142'))data={result_id:142,project_id:42,mine_fid:1,year:2024,vector_status:'ready',current_revision_no:0,classes,current_feature_collection:{type:'FeatureCollection',features:[feature]}};
      else if(u.pathname.endsWith('/source-imagery'))data={available:false,reason:'测试无影像'};
      else if(req.method()==='GET'&&u.pathname.endsWith('/revisions'))data={current_revision_no:0,revisions:[]};
      else if(u.pathname.endsWith('/geometry/validate'))data={items:JSON.parse(req.postData()).geometries.map(()=>({ok:true}))};
      else if(u.pathname.endsWith('/geometry/topology-check')){checks++;data={complete:true,fingerprint:'a'.repeat(64),overlaps,coverage:{lost_area_m2:1,gained_area_m2:0,lost_bounds:[102.70,25.05,102.71,25.06],lost_feature_ids:['auto-142-1']}};}
      else if(u.pathname.endsWith('/revisions/checked')){saved=JSON.parse(req.postData());data={current_revision_no:1,feature_collection:saved.feature_collection};}
      else throw Error(`未提供 fixture: ${u.pathname}`);
      return route.fulfill({headers,json:{success:true,code:0,data}});
    });
    const page=await ctx.newPage();
    await page.goto(`${base}/classification-results/editor?project_id=42&result_id=142`);
    await page.getByText('当前版本已保存',{exact:true}).waitFor();
    await page.locator('.mapbox-gl-draw_polygon').waitFor();
    await page.waitForTimeout(1200);
    const editorState = async (mode) => page.evaluate(async (mode) => {
      function find(v) { if (!v || typeof v !== 'object') return null; if (v.component) { if (v.component.type?.name === 'ClassificationResultEditor') return v.component.proxy; return find(v.component.subTree); } if (Array.isArray(v.children)) for (const child of v.children) { const found = find(child); if (found) return found; } return null; }
      const editor = find(document.querySelector('#app')._vnode);
      if (mode === 'direct_select') editor.changeDrawMode(mode, { featureId: editor.draw.getAll().features[0].id });
      if (mode === 'simple_select') editor.changeDrawMode(mode);
      await editor.$nextTick();
      return { mode: editor.draw.getMode(), opacity: editor.map.getPaintProperty('gl-draw-vertex-outer.hot', 'circle-opacity') };
    }, mode);
    assert.equal((await editorState()).opacity, 0, '普通选择不显示顶点');
    const editing = await editorState('direct_select');
    assert.equal(editing.mode, 'direct_select');
    assert.equal(editing.opacity, 1, '顶点编辑时恢复顶点');
    await editorState('simple_select');

    await page.getByRole('button',{name:'版本记录',exact:true}).click();
    await page.getByText('对比历史版本，回滚会创建新版本',{exact:true}).waitFor();
    await page.getByRole('button',{name:'图斑属性',exact:true}).click();
    await page.getByRole('button',{name:'检查几何',exact:true}).click();
    await page.getByText('位置改变 · 不同地类').waitFor();
    await page.getByRole('button',{name:'定位新增处'}).click();
    await page.getByRole('button',{name:'定位减少处'}).click();
    await page.screenshot({path:process.env.TOPOLOGY_SCREENSHOT || path.join(require('node:os').tmpdir(),'yunnan-topology.png'),fullPage:true});
    await page.locator('.class-option').nth(2).click();
    await page.getByRole('button',{name:'保存新版本',exact:true}).click();
    await page.getByText('几何变化确认',{exact:true}).waitFor();
    await page.getByRole('button',{name:'继续保存',exact:true}).click();
    await page.getByText('已保存为 V1',{exact:false}).waitFor();
    assert.equal(checks,2);
    assert.equal(saved.confirm_new_overlap,true);
    assert.equal(saved.topology_fingerprint,'a'.repeat(64));
    assert.equal(saved.feature_collection.features[0].properties.class_code,2);
    console.log('PASS: 几何报告、增减定位和确认受检保存；浏览器请求白名单启用');
  } finally {if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
})().catch(error=>{console.error(error);process.exitCode=1;});
