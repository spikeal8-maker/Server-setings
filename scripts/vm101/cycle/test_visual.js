'use strict';
// node test_visual.js [--browser] (offline, temporary synthetic inputs only)
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {jpeg, comparePair, threshold, measure} = require('./visual.js');

function solid(width, height, gray=120) {
  return {width, height, data:new Uint8ClampedArray(width*height*4).fill(gray)};
}

async function unit(dir) {
  const diff = (current, baseline) => comparePair({current, baseline, threshold});
  const base = solid(100,50);
  assert.equal((await diff(base,base)).changed_pct, 0);
  assert.equal((await diff(solid(100,50,136),base)).changed_pct, 0);
  assert.equal((await diff(solid(100,50,137),base)).changed_pct, 100);
  assert.equal((await diff(solid(1,1,1),solid(1,1,100))).changed_pixels, 1);
  const resized = await diff(solid(50,50),base);
  assert.equal(resized.same_size,false);
  assert.equal(resized.changed_pct,100);
  const noise = solid(100,50);
  for (let i=0; i<noise.data.length; i+=4) noise.data[i] += i%8 ? 24 : -24;
  const low = await diff(noise,base);
  assert.equal(low.changed_pct,0);
  assert.equal(low.mean_abs_error,8);
  const patch = solid(100,50);
  for (let y=0; y<50; y++) for (let x=0; x<50; x++) patch.data[4*(y*100+x)] += 120;
  const high = await diff(patch,base);
  assert.equal(high.changed_pct,51);
  assert.equal(high.changed_pixels,2550);
  assert.equal(high.compared_pixels,5000);
  assert.equal(high.mean_abs_error,20);
  assert.deepEqual(await diff(base,patch),high);
  const file=path.join(dir,'fake.jpg');
  fs.writeFileSync(file, Buffer.from('not a jpeg'));
  assert.throws(()=>jpeg(file));
  fs.writeFileSync(file, Buffer.from('ffd8ffc0000808ffffffffff00ffd9','hex'));
  assert.throws(()=>jpeg(file));
  fs.symlinkSync(file, path.join(dir,'link.jpg'));
  assert.throws(()=>jpeg(path.join(dir,'link.jpg')));
  console.log('Visual unit tests OK');
}

async function browserTest(dir) {
  const {chromium} = require('playwright');
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage({offline:true,serviceWorkers:'block'});
    const images = await page.evaluate(()=>{
      const photo=(w,h,patch,quality)=>{
        const cv=document.createElement('canvas');
        cv.width=w;cv.height=h;
        const ctx=cv.getContext('2d');
        ctx.fillStyle='#419983';
        ctx.fillRect(0,0,w,h);
        if(patch){ctx.fillStyle='#ed2411';ctx.fillRect(0,0,w/2,h/2);}
        return cv.toDataURL('image/jpeg',quality).split(',')[1];
      };
      return {desktop:photo(1366,800,false,.68),'base-desktop':photo(1366,800,false,.76),
              mobile:photo(390,844,true,.68),'base-mobile':photo(390,844,false,.76)};
    });
    for(const [name,b64] of Object.entries(images))
      fs.writeFileSync(path.join(dir,name+'.jpg'),Buffer.from(b64,'base64'));
  } finally {await browser.close();}
  const report = await measure(dir);
  assert.equal(report.desktop.changed_pct,0);
  assert(report.mobile.changed_pct>24 && report.mobile.changed_pct<27);
  assert.equal(report.max_changed_pct,report.mobile.changed_pct);
  console.log(JSON.stringify(report));
}

(async()=>{
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'vm101-compare-'));
  try{
    await unit(dir);
    if(process.argv.includes('--browser'))await browserTest(dir);
  } finally {fs.rmSync(dir,{recursive:true,force:true});}
})().catch(err=>{console.error(err.message);process.exitCode=1;});
