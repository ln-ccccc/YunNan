'use strict';
// 合成成果和 localhost 静态文件，不访问真实项目或生产服务。
const assert = require('node:assert/strict');
const path = require('node:path');
const express = require(process.env.EXPRESS_PACKAGE || 'express');
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const app = express();
app.use(express.static(path.resolve(__dirname, '../../frontend/dist'), { dotfiles: 'allow' }));
app.use((_req, res) => res.sendFile(path.resolve(__dirname, '../../frontend/dist/index.html'), { dotfiles: 'allow' }));
const classes = ['草地','林地','建筑','道路','裸地','水体'].map((name, class_code) => ({class_code,class_name_zh:name,class_name:String(class_code)}));
const feature = {type:'Feature',id:'draw-1',properties:{feature_id:'auto-142-1',class_code:1},geometry:{type:'Polygon',coordinates:[[[102.70,25.05],[102.72,25.05],[102.72,25.07],[102.70,25.07],[102.70,25.05]]]}};
const listKeys = (p) => p.evaluate(() => new Promise((resolve,reject)=>{const req=indexedDB.open('geoview-edit-drafts');req.onerror=()=>reject(req.error);req.onsuccess=()=>{const tx=req.result.transaction('drafts','readonly'), keys=[];tx.objectStore('drafts').openCursor().onsuccess=e=>{const c=e.target.result;if(c){if(String(c.key).startsWith('42:142:'))keys.push(String(c.key));c.continue();}};tx.oncomplete=()=>resolve(keys);tx.onerror=()=>reject(tx.error);};}));
(async()=>{
 const server=await new Promise(resolve=>{const s=app.listen(0,'127.0.0.1',()=>resolve(s));});
 const base=`http://127.0.0.1:${server.address().port}`; let browser;
 try {
  browser=await chromium.launch({channel:'msedge',headless:true});
  const ctx=await browser.newContext({viewport:{width:1440,height:1000}});
  ctx.on('page',p=>p.on('dialog',d=>d.accept().catch(()=>{})));
  await ctx.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin===base)return route.continue();
   if(u.origin!=='http://127.0.0.1:25008'&&u.origin!=='http://localhost:25008')return route.abort('blockedbyclient');
   const headers={'Access-Control-Allow-Origin':base,'Access-Control-Allow-Credentials':'true','Access-Control-Allow-Headers':'content-type','Access-Control-Allow-Methods':'GET, POST, OPTIONS'};
   if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});
   let data;
   if(u.pathname==='/api/auth/session')data={authenticated:true,username:'fixture'};
   else if(u.pathname.endsWith('/classification-results/142'))data={result_id:142,project_id:42,mine_fid:1,year:2024,vector_status:'ready',current_revision_no:0,classes,current_feature_collection:{type:'FeatureCollection',features:[feature]}};
   else if(u.pathname.endsWith('/source-imagery'))data={available:false,reason:'测试无影像'};
   else if(req.method()==='GET'&&u.pathname.endsWith('/revisions'))data={current_revision_no:0,revisions:[]};
   else if(req.method()==='POST'&&u.pathname.endsWith('/geometry/validate'))data={items:JSON.parse(req.postData()).geometries.map(()=>({ok:true}))};
   else throw Error(`未提供 fixture: ${u.pathname}`);
   return route.fulfill({headers,json:{success:true,code:0,data}});
  });
  const url=`${base}/classification-results/editor?project_id=42&result_id=142`;
  const a=await ctx.newPage();await a.goto(url);await a.getByText('当前版本已保存',{exact:true}).waitFor();await a.locator('.mapbox-gl-draw_polygon').waitFor();await a.waitForTimeout(1800);
  const box=await a.locator('.classification-map canvas').boundingBox();await a.mouse.click(box.x+box.width/2,box.y+box.height/2);await a.locator('.selection-count').waitFor();await a.locator('.class-option').nth(2).click();await a.waitForTimeout(1200);
  const original=await listKeys(a);assert.equal(original.length,1);
  const b=await ctx.newPage();await b.goto(url);await b.getByText('恢复未保存的修改',{exact:false}).first().waitFor({timeout:30000});await b.getByRole('button',{name:'恢复修改',exact:true}).click();await b.waitForTimeout(1200);
  assert((await listKeys(a)).includes(original[0]),'恢复并落盘不能删除另一个活跃页签的草稿');
  await b.getByRole('button',{name:'放弃全部修改',exact:true}).click();await b.getByRole('button',{name:'放弃修改',exact:true}).click();await b.waitForTimeout(700);
  assert((await listKeys(a)).includes(original[0]),'放弃当前修改不能删除其他页签的草稿');
  await a.reload();await a.getByText('恢复未保存的修改',{exact:false}).first().waitFor({timeout:30000});await a.getByRole('button',{name:'恢复修改',exact:true}).click();await a.getByText('存在未保存编辑',{exact:false}).first().waitFor();
  console.log('PASS: 两个标签页恢复、放弃和原页刷新后草稿仍可恢复');
 } finally {if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1});
