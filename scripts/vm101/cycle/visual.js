'use strict';
// Run with node - < visual.js in the disposable browser container only.
const fs = require('node:fs');
const path = require('node:path');
const threshold = 16;

function jpeg(file) {
  const fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK);
  try {
    const stat = fs.fstatSync(fd);
    if (!stat.isFile() || stat.nlink !== 1 || stat.size < 8 || stat.size > 650000)
      throw Error('invalid image file');
    const buf = Buffer.alloc(stat.size);
    if (fs.readSync(fd, buf, 0, buf.length, 0) !== buf.length ||
        buf.readUIntBE(0, 3) !== 0xffd8ff || buf.readUInt16BE(buf.length - 2) !== 0xffd9)
      throw Error('invalid image file');
    // Reject oversized JPEG frames before asking Chromium to allocate an image.
    for (let i = 2; i + 8 < buf.length;) {
      if (buf[i++] !== 0xff) break;
      while (i < buf.length && buf[i] === 0xff) i++;
      const marker = buf[i++];
      if (i + 2 > buf.length || marker === 0xda || marker === 0xd9) break;
      const len = buf.readUInt16BE(i);
      if (len < 2 || i + len > buf.length) break;
      if ([0xc0, 0xc1, 0xc2].includes(marker)) {
        if (len < 8) break;
        const h = buf.readUInt16BE(i + 3), w = buf.readUInt16BE(i + 5);
        if (!h || !w || w > 4096 || h > 4096 || w*h > 4000000) break;
        return buf.toString('base64');
      }
      i += len;
    }
    throw Error('invalid JPEG frame');
  } finally { fs.closeSync(fd); }
}

// This complete function executes in the offline Chromium renderer.
// The RGBA input path is used by the pure Node tests.
async function comparePair({current, baseline, threshold}) {
  async function decode(src) {
    if (typeof src !== 'string') return src;
    const bytes = Uint8Array.from(atob(src), c => c.charCodeAt(0));
    const image = await createImageBitmap(new Blob([bytes], {type:'image/jpeg'}));
    try {
      const {width:w, height:h} = image;
      if (w*h > 4000000 || w > 4096 || h > 4096) throw Error('invalid size');
      const canvas = document.createElement('canvas');
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext('2d', {willReadFrequently:true});
      ctx.drawImage(image, 0, 0);
      return ctx.getImageData(0, 0, w, h);
    } finally { image.close(); }
  }
  const a = await decode(current), b = await decode(baseline);
  const w = a.width, h = a.height;
  const meta = {width:w, height:h, base_width:b.width, base_height:b.height,
                same_size:w === b.width && h === b.height};
  if (!meta.same_size) {
    // Never stretch the baseline. A viewport mismatch fails comparison.
    const n = Math.max(w*h, b.width*b.height);
    return {...meta, changed_pct:100, changed_pixels:n, compared_pixels:n, mean_abs_error:null};
  }
  const count = w*h;
  let changed = 0, absolute = 0;
  // Separable 3x3 box filter of signed RGB deltas. The raw mean absolute
  // error still reports small changes suppressed in the thresholded score.
  const columns = new Int32Array(w*3);
  function add(y, sign) {
    for (let x=0, p=y*w*4; x<w; x++, p+=4) {
      for (let c=0; c<3; c++) {
        const d = a.data[p+c] - b.data[p+c];
        columns[3*x+c] += sign*d;
        if (sign > 0) absolute += Math.abs(d);
      }
    }
  }
  add(0, 1);
  for (let y=0; y<h; y++) {
    if (y > 1) add(y-2, -1);
    if (y+1 < h) add(y+1, 1);
    const rows = 1 + (y>0) + (y+1<h);
    for (let x=0; x<w; x++) {
      const first = Math.max(0,x-1), last = Math.min(w-1,x+1);
      const limit = threshold*rows*(last-first+1);
      for (let c=0; c<3; c++) {
        let sum = 0;
        for (let xx=first; xx<=last; xx++) sum += columns[3*xx+c];
        if (Math.abs(sum) > limit) { changed++; break; }
      }
    }
  }
  return {...meta, changed_pixels:changed, compared_pixels:count,
          changed_pct:Number((100*changed/count).toFixed(5)),
          mean_abs_error:Number((absolute/(3*count)).toFixed(4))};
}

async function measure(dir='/tmp') {
  const pairs = ['desktop','mobile'].map(name=>[name, {
    current:jpeg(path.join(dir,name+'.jpg')),
    baseline:jpeg(path.join(dir,'base-'+name+'.jpg')), threshold
  }]);
  const {chromium} = require('playwright');
  const browser = await chromium.launch({headless:true, args:['--disable-background-networking']});
  try {
    const page = await browser.newPage({offline:true, serviceWorkers:'block'});
    await page.route('**/*', route=>route.abort());
    const report = {threshold};
    for (const [name,args] of pairs) report[name] = await page.evaluate(comparePair, args);
    report.max_changed_pct = Math.max(report.desktop.changed_pct, report.mobile.changed_pct);
    return report;
  } finally { await browser.close(); }
}

module.exports = {comparePair, measure, jpeg, threshold};
if (require.main === module || module.id === '[stdin]') {
  measure().then(report => process.stdout.write(JSON.stringify(report)+'\n')).catch(()=>{
    process.exitCode = 1;
    process.stdout.write('{"error":"visual_comparison_failed"}\n');
  });
}
