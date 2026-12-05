'use strict';
// 浏览器仅访问本地静态站，后端使用不落盘的合成夹具。
const assert = require('node:assert/strict');
const path = require('node:path');
const express = require(process.env.EXPRESS_PACKAGE || 'express');
const {chromium} = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const app=express();
app.use(express.static(path.resolve(__dirname,'../../frontend/dist'),{dotfiles:'allow'}));
app.use((_req,res)=>res.sendFile(path.resolve(__dirname,'../../frontend/dist/index.html'),{dotfiles:'allow'}));
const square=(x0,x1)=>({type:'Polygon',coordinates:[[[x0,25.05],[x1,25.05],[x1,25.07],[x0,25.07],[x0,25.05]]]});
const feature={type:'Feature',id:'draw-1',properties:{feature_id:'auto-142-1',class_code:1},geometry:square(102.70,102.72)};
const editorState=()=>{
 const walk=(v)=>{if(!v||typeof v!=='object')return null;if(v.component){if(v.component.type?.name==='ClassificationResultEditor')return v.component.proxy;return walk(v.component.subTree);}if(Array.isArray(v.children))for(const c of v.children){const x=walk(c);if(x)return x;}return v.suspense?walk(v.suspense.activeBranch):null;};
 const e=walk(document.querySelector('#app')._vnode);return e.draw.getAll();
};
(async()=>{
 const server=await new Promise(resolve=>{const s=app.listen(0,'127.0.0.1',()=>resolve(s));});
 const base=`http://127.0.0.1:${server.address().port}`;let browser;
 try {
  browser=await chromium.launch({channel:'msedge',headless:true});
  const ctx=await browser.newContext({viewport:{width:1366,height:768}});
  await ctx.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());if(u.origin===base)return route.continue();
   if(!['http://127.0.0.1:25008','http://localhost:25008'].includes(u.origin))return route.abort('blockedbyclient');
   const headers={'Access-Control-Allow-Origin':base,'Access-Control-Allow-Credentials':'true','Access-Control-Allow-Headers':'content-type','Access-Control-Allow-Methods':'GET, POST, OPTIONS'};
   if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});let data;
   if(u.pathname==='/api/auth/session')data={authenticated:true,username:'fixture'};
   else if(u.pathname.endsWith('/classification-results/142'))data={result_id:142,project_id:42,mine_fid:1,year:2024,vector_status:'ready',current_revision_no:0,classes:[{class_code:1,class_name:'forest',class_name_zh:'林地'}],current_feature_collection:{type:'FeatureCollection',features:[feature]}};
   else if(u.pathname.endsWith('/source-imagery'))data={available:false,reason:'测试无影像'};
   else if(req.method()==='GET'&&u.pathname.endsWith('/revisions'))data={current_revision_no:0,revisions:[]};
   else if(u.pathname.endsWith('/geometry/validate'))data={items:JSON.parse(req.postData()).geometries.map(()=>({ok:true}))};
   else if(u.pathname.endsWith('/geometry/split')){const body=JSON.parse(req.postData());assert.equal(body.line.coordinates.length,2);data={outcome:'changed',geometries:[square(102.70,102.71),square(102.71,102.72)],original_area_m2:100,areas_m2:[50,50]};}
   else if(u.pathname.endsWith('/geometry/topology-check')){const body=JSON.parse(req.postData());assert([1,2].includes(body.feature_collection.features.length));if(body.feature_collection.features.length===1)assert.equal(body.feature_collection.features[0].properties.feature_id,'auto-142-1');data={complete:true,fingerprint:'a'.repeat(64),overlaps:[],coverage:{lost_area_m2:0,gained_area_m2:0}};}
   else throw Error(`未提供 fixture: ${u.pathname}`);
   return route.fulfill({headers,json:{success:true,code:0,data}});
  });
  const page=await ctx.newPage();await page.goto(`${base}/classification-results/editor?project_id=42&result_id=142`);
  await page.getByText('当前版本已保存',{exact:true}).waitFor();await page.locator('.mapbox-gl-draw_polygon').waitFor();await page.waitForTimeout(1000);
  const box=await page.locator('.classification-map canvas').boundingBox();
  await page.mouse.click(box.x+box.width/2,box.y+box.height/2);await page.locator('.selection-count').waitFor();
  async function preview(){await page.getByRole('button',{name:'拆分选中图斑'}).click();const overlay=page.locator('.split-drawing-overlay');await overlay.click({position:{x:box.width/2,y:box.height/3}});await overlay.click({position:{x:box.width/2,y:box.height*2/3}});await page.getByRole('button',{name:'预览拆分'}).click();await page.getByText('拆分预览',{exact:true}).waitFor();}
  await preview();assert.equal((await page.evaluate(editorState)).features.length,1);
  await page.getByRole('button',{name:'取消拆分'}).click();assert.equal((await page.evaluate(editorState)).features.length,1);
  await preview();await page.screenshot({path:process.env.SPLIT_SCREENSHOT || path.join(require('node:os').tmpdir(),'yunnan-split.png')});
  await page.getByRole('button',{name:'确认拆分'}).click();
  let state=await page.evaluate(editorState);assert.equal(state.features.length,2);assert(state.features.every(x=>x.properties.class_code===1&&x.properties.feature_id.startsWith('client-')));
  await page.getByRole('button',{name:'撤销',exact:true}).click();state=await page.evaluate(editorState);assert.equal(state.features.length,1);assert.equal(state.features[0].properties.feature_id,'auto-142-1');
  await page.getByRole('button',{name:'重做',exact:true}).click();state=await page.evaluate(editorState);assert.equal(state.features.length,2);
  await page.getByRole('button',{name:'撤销',exact:true}).click();
  const featureList = page.locator('details.feature-list').filter({has: page.locator('summary', {hasText:'图斑列表'})});
  if (!(await featureList.evaluate(el => el.open))) await featureList.locator('summary').click();
  await page.locator('.feature-row').filter({hasText:'auto-142-1'}).click();await page.locator('.selection-count').waitFor();
  async function redraw(){await page.getByRole('button',{name:'重画选中图斑'}).click();const overlay=page.locator('.split-drawing-overlay');for(const [x,y] of [[.4,.4],[.6,.4],[.6,.6],[.4,.6]])await overlay.click({position:{x:box.width*x,y:box.height*y}});await page.getByRole('button',{name:'预览重画'}).click();await page.getByText('重画预览',{exact:true}).waitFor();}
  await redraw();assert.deepEqual((await page.evaluate(editorState)).features[0].geometry,feature.geometry);
  if(process.env.REDRAW_SCREENSHOT)await page.screenshot({path:process.env.REDRAW_SCREENSHOT});
  await page.getByRole('button',{name:'取消重画'}).click();assert.deepEqual((await page.evaluate(editorState)).features[0].geometry,feature.geometry);
  await redraw();await page.getByRole('button',{name:'确认重画'}).click();state=await page.evaluate(editorState);
  assert.equal(state.features.length,1);assert.equal(state.features[0].properties.feature_id,'auto-142-1');assert.notDeepEqual(state.features[0].geometry,feature.geometry);
  await page.getByRole('button',{name:'撤销',exact:true}).click();state=await page.evaluate(editorState);assert.deepEqual(state.features[0].geometry,feature.geometry);
  console.log('PASS: 拆分和重画的预览、取消、确认与原子撤销；浏览器白名单启用');
 } finally {if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
})().catch(error=>{console.error(error);process.exitCode=1;});
