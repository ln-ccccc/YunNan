'use strict';
// 浏览器内拦截 HTTP：409 与草稿恢复只使用合成数据，不访问真实成果。
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base = process.env.GEOVIEW_UI_URL || 'http://127.0.0.1:23000';
let revision = 0;
let saveRequests = 0;
const classes = ['草地','林地','建筑','道路','裸地','水体'].map((name, class_code) => ({class_code,class_name_zh:name,class_name:String(class_code)}));
const feature = {type:'Feature',id:'draw-1',properties:{feature_id:'auto-142-1',class_code:1},geometry:{type:'Polygon',coordinates:[[[102.70,25.05],[102.72,25.05],[102.72,25.07],[102.70,25.07],[102.70,25.05]]]}};
(async()=>{
 const browser=await chromium.launch({channel:'msedge',headless:true});
 try {
  const ctx=await browser.newContext({viewport:{width:1440,height:1000}});
  await ctx.route('**/api/**',async route=>{
   const req=route.request(), url=new URL(req.url()), endpoint=url.pathname;
   const headers={'Access-Control-Allow-Origin':base,'Access-Control-Allow-Credentials':'true','Access-Control-Allow-Headers':'content-type','Access-Control-Allow-Methods':'GET, POST, OPTIONS'};
   if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});
   let data;
   if(endpoint==='/api/auth/session')data={authenticated:true,username:'test'};
   else if(endpoint.endsWith('/classification-results/142'))data={result_id:142,project_id:42,mine_fid:1,year:2024,vector_status:'ready',current_revision_no:revision,classes,current_feature_collection:{type:'FeatureCollection',features:[feature]}};
   else if(endpoint.endsWith('/source-imagery'))data={available:false,reason:'无测试影像'};
   else if(req.method()==='GET'&&endpoint.endsWith('/revisions'))data={current_revision_no:revision,revisions:[]};
   else if(req.method()==='POST'&&endpoint.endsWith('/geometry/validate'))data={items:JSON.parse(req.postData()).geometries.map(()=>({ok:true}))};
   // 第二批起保存分两步：先只读几何检查，再带指纹走受检保存。旧 POST …/revisions 编辑器不再使用，不提供 fixture。
   else if(req.method()==='POST'&&endpoint.endsWith('/geometry/topology-check'))data={complete:true,fingerprint:'f'.repeat(64),overlaps:[],coverage:{lost_area_m2:0,gained_area_m2:0}};
   else if(req.method()==='POST'&&endpoint.endsWith('/revisions/checked')){
    const body=JSON.parse(req.postData()||'{}');
    assert.equal(body.topology_fingerprint,'f'.repeat(64),'受检保存必须携带几何检查返回的指纹');
    saveRequests++;revision=1;return route.fulfill({status:409,headers,json:{success:false,code:1,msg:'冲突',data:{details:{base_revision_no:0,current_revision_no:1}}}});
   }
   else throw Error(`未提供 fixture: ${endpoint}`);
   return route.fulfill({headers,json:{success:true,code:0,data}});
  });
  const p=await ctx.newPage();await p.goto(`${base}/classification-results/editor?project_id=42&result_id=142`);
  await p.getByText('当前版本已保存',{exact:true}).waitFor();
  await p.locator('.mapbox-gl-draw_polygon').waitFor(); await p.waitForTimeout(3000);
  await p.keyboard.press('Control+s'); await p.waitForTimeout(300);
  assert.equal(saveRequests,0,'没有未保存修改时 Ctrl+S 不应提交保存');
  const canvas=p.locator('.classification-map canvas'); const box=await canvas.boundingBox();
  await p.mouse.click(box.x+box.width/2,box.y+box.height/2); await p.locator('.selection-count').waitFor();
  await p.locator('.class-option').nth(2).click(); await p.getByRole('button',{name:'保存新版本'}).click();
  await p.getByText('该成果已有新版本',{exact:false}).first().waitFor();
  await p.getByRole('button',{name:'重新加载'}).click(); await p.getByRole('button',{name:'保留草稿并继续'}).click();
  const stale=p.locator('.el-message-box').filter({hasText:'发现旧版本的草稿'}); await stale.waitFor({timeout:20000}); await stale.locator('.el-message-box__headerbtn').click();
  await p.getByText('当前版本已保存',{exact:true}).waitFor(); await p.waitForTimeout(500);
  const box2=await canvas.boundingBox(); await p.mouse.click(box2.x+box2.width/2,box2.y+box2.height/2); await p.locator('.selection-count').waitFor();
  await p.locator('.class-option').nth(3).click(); await p.waitForTimeout(1200);
  const drafts=await p.evaluate(()=>new Promise((resolve,reject)=>{const req=indexedDB.open('geoview-edit-drafts');req.onerror=()=>reject(req.error);req.onsuccess=()=>{const tx=req.result.transaction('drafts','readonly'), rows=[];tx.objectStore('drafts').openCursor().onsuccess=e=>{const c=e.target.result;if(c){if(String(c.key).startsWith('42:142:'))rows.push({baseRevision:c.value.baseRevision});c.continue();}};tx.oncomplete=()=>resolve(rows);tx.onerror=()=>reject(tx.error);};}));
  assert.ok(drafts.some(x=>x.baseRevision===0),'旧版本草稿必须保留'); assert.ok(drafts.some(x=>x.baseRevision===1),'新版本编辑应另存草稿');
  console.log('PASS: 无修改时 Ctrl+S 不保存；409 后保留旧基准草稿，新版本编辑使用独立草稿');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
