// متصفح حقيقي اختياري لنبض (NABD_RENDER=1). يحتاج: npm i playwright && npx playwright install chromium
// الاستخدام: node render.js URL  ← يطبع JSON {html, final}
const {chromium} = require('playwright');
(async () => {
  const url = process.argv[2];
  if (!/^https?:\/\//i.test(url || '')) { console.error('bad url'); process.exit(2); }
  const b = await chromium.launch({args: ['--no-sandbox']});
  try {
    const ctx = await b.newContext({viewport: {width: 390, height: 844}, locale: 'ar-SA',
      userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1'});
    const p = await ctx.newPage();
    // لا نحمّل الصور والخطوط والفيديو: أسرع وأخف
    await p.route('**/*', r => ['image', 'font', 'media'].includes(r.request().resourceType()) ? r.abort() : r.continue());
    await p.goto(url, {waitUntil: 'domcontentloaded', timeout: 40000});
    for (let i = 0; i < 6; i++) { await p.mouse.wheel(0, 1400); await p.waitForTimeout(400); }
    await p.waitForTimeout(2500);
    process.stdout.write(JSON.stringify({html: await p.content(), final: p.url()}));
  } catch (e) { console.error(String(e.message).slice(0, 200)); process.exitCode = 2; }
  await b.close();
})();
