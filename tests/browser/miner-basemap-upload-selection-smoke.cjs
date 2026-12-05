'use strict';
// 上传完成后，当前项目中应选中并显示刚上传的底图，即使候选列表超过一页；
// 上传失败（同名重传被拒）时，当前选中的底图与候选列表都不得改变。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const express = require(process.env.EXPRESS_PACKAGE || 'express');
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const root = path.resolve(__dirname, '../../miner/dist');
const overview = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../fixtures/project-hub-v1/overview-ready.json'), 'utf8')).data;
const app = express();
app.use(express.static(root, {dotfiles:'allow'}));
app.use((_req,res) => res.sendFile(path.join(root, 'index.html'), {dotfiles:'allow'}));
const oldCandidates = Array.from({length: 9}, (_,i) => ({candidate:`incoming/old-${i}.tif`,filename:`old-${i}.tif`,intersects_mines:true,type:'raster',size_bytes:100}));
const uploaded = {candidate:'incoming/new.tif',filename:'new.tif',intersects_mines:true,type:'raster',size_bytes:100};
(async()=>{
  const server=await new Promise(resolve=>{const s=app.listen(0,'127.0.0.1',()=>resolve(s));});
  const base=`http://127.0.0.1:${server.address().port}`; let browser; let didUpload=false; let rejectUpload=false;
  try {
    browser=await chromium.launch({channel:'msedge',headless:true});
    const ctx=await browser.newContext({viewport:{width:1366,height:768}});
    await ctx.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.origin!==base) return route.abort('blockedbyclient');
      if(!url.pathname.startsWith('/api/')) return route.continue();
      const p=url.pathname;let data;
      if(p==='/api/auth/session') data={authenticated:true,username:'fixture'};
      else if(p==='/api/projects') data={items:[overview.summary]};
      else if(p==='/api/stats/overview') data={};
      else if(p.endsWith('/overview')) data=overview;
      else if(p.endsWith('/spatial/basemap-upload')) {if(rejectUpload)return route.fulfill({status:409,json:{success:false,code:1,msg:'incoming/ 已存在同名底图，请重命名后重试'}});didUpload=true;data=uploaded;}
      else if(p.endsWith('/spatial/basemap-candidates')) data={items:didUpload?[...oldCandidates,uploaded]:oldCandidates};
      else if(p.endsWith('/spatial')) data={map_ready:false,missing_resources:['basemap'],jobs:[],resources:[{resource_type:'mine_vector',status:'active'}]};
      else if(p.endsWith('/geojson')) data={type:'FeatureCollection',features:[]};
      else if(/\/(assets|timeline|exports|backups|retained|parcel-summary|indices|candidates)$/.test(p)) data={items:[]};
      else if(p==='/api/projects/42') data=overview.summary;
      else throw Error(`未提供 fixture: ${req.method()} ${p}`);
      await route.fulfill({json:{success:true,code:0,data}});
    });
    const page=await ctx.newPage();await page.goto(`${base}/#/projects`);
    await page.locator('.project-card').first().click();
    const panel=page.locator('#spatial-resources');
    await panel.getByRole('button',{name:'配置空间资源'}).click();
    await panel.locator('.basemap-upload-btn input').setInputFiles({name:'new.tif',mimeType:'image/tiff',buffer:Buffer.from('fixture')});
    const row=panel.locator('.candidate-item').filter({hasText:'new.tif'});
    await row.waitFor({timeout:10000});
    assert.equal(await row.locator('input').isChecked(),true,'上传后必须选中新底图');
    assert.equal(await panel.locator('.candidate-item input:checked').count(),1);
    console.log('PASS: 上传后的底图跨页可见并被选中，请求白名单启用');
    // 上传失败（同名重传被 409 拒绝）：选中的仍是上一步的底图，候选列表里不出现失败的文件
    rejectUpload=true;
    await panel.locator('.basemap-upload-btn input').setInputFiles({name:'dup.tif',mimeType:'image/tiff',buffer:Buffer.from('fixture')});
    await panel.locator('.error-text').filter({hasText:/同名|失败/}).first().waitFor({timeout:10000});
    assert.equal(await panel.locator('.candidate-item input:checked').count(),1,'上传失败后仍应只有一个选中项');
    assert.equal(await row.locator('input').isChecked(),true,'上传失败后仍选中原来的底图');
    assert.equal(await panel.locator('.candidate-item').filter({hasText:'dup.tif'}).count(),0,'上传失败的文件不得出现在候选列表');
    console.log('PASS: 上传失败时提示原因，选中项与候选列表保持不变');
  } finally {if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
})().catch(error=>{console.error(error);process.exitCode=1;});
