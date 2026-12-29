const {chromium}=require('playwright');
(async()=>{
 const {port,profile,selector,expect,click,after}=JSON.parse(process.argv[2]);
 const browser=await chromium.launch({headless:true});
 try {
 for(const [name,width,height] of [['desktop',1366,800],['mobile',390,844]]){
  const page=await browser.newPage({viewport:{width,height},isMobile:name==='mobile',hasTouch:name==='mobile'});
  const faults=[];page.on('pageerror',e=>faults.push(e.name));
  const base='http://127.0.0.1:'+port+'/';
  const start=Date.now();
  const response=await page.goto(base,{waitUntil:'domcontentloaded',timeout:25000});
  if(!response.ok())throw Error('HTTP '+response.status());
  const target=selector||(profile==='asa-lab'?'#guestSignIn:visible, #root button:visible, #root a:visible':'')||(profile==='football'?'#root > :not(.game-boot)':'body');
  await page.locator(target).first().waitFor({state:'visible',timeout:25000});
  if(expect)await page.getByText(expect,{exact:false}).first().waitFor({timeout:10000});
  if(profile==="asa-lab"){await page.getByText(/Войти|Регистрация|Вход/).filter({visible:true}).first().waitFor({state:"visible",timeout:12000});await page.evaluate(()=>document.fonts.ready);}
  const ready=Date.now()-start;
  const before=await page.locator('body').innerText();
  if(!before.trim() && !await page.locator('canvas,svg,img').count())throw Error('Empty page');
  await page.screenshot({path:'/tmp/'+name+'.jpg',type:'jpeg',quality:68,timeout:10000});
  if(click)await page.locator(click).first().click({timeout:6000});
  if(after)await page.getByText(after,{exact:false}).first().waitFor({timeout:8000});
  if(click)await page.screenshot({path:'/tmp/'+name+'.jpg',type:'jpeg',quality:68,timeout:10000});
  console.log(JSON.stringify({name,width,height,status:response.status(),ready_ms:ready,buttons:await page.locator('button').count(),clicked:!!click,errors:faults.slice(0,6)}));
  if(faults.length)throw Error('JavaScript errors');
  await page.close();
 }
 }finally{await browser.close()}
})().catch(err=>{console.error(err.message.slice(0,500));process.exit(1)})
