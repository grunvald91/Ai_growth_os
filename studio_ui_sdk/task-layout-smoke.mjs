// Tasks responsive + theme regression using real Growth v4 and ServGo Air CSS.
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile} from "node:fs/promises";
import {resolve} from "node:path";
import {chromium} from "playwright";

const base=resolve("../app/api/assets");
const v4=await readFile(resolve(base,"growth_os_v4_preview.html"),"utf8");
const workSource=await readFile(resolve("../app/api/content_studio_work_ui.py"),"utf8");
const workCss=workSource.match(/CSS = r"""([\s\S]*?)"""/)?.[1];
const workJs=workSource.match(/JS = r"""([\s\S]*?)"""/)?.[1];
assert.ok(workCss && workJs);
const cssFiles={
  "/tokens.css":await readFile(resolve(base,"servgo-air-tokens.css"),"utf8"),
  "/soft.css":await readFile(resolve(base,"servgo-soft-tokens.css"),"utf8"),
  "/adapter.css":await readFile(resolve(base,"growth-servgo-air.css"),"utf8"),
  "/work.css":workCss,
};
const company="11111111-1111-4111-8111-111111111111";
const statuses=[
  ["queued","В очереди"],
  ["running","В работе"],
  ["review","Требует решения"],
  ["done","Готово"],
  ["error","Ошибка"],
];
const card=(state,label,index)=>'<article class="sg-resource-widget" data-sg-resource-widget="task">'+
  '<a class="sg-work-item sg-work-'+state+'" href="/studio/products/'+company+'/tasks/'+index+'">'+
  '<span class="sg-work-state-icon sg-work-icon-'+state+'" aria-hidden="true">◷</span>'+
  '<span class="sg-work-item-head"><span class="sg-work-kind">Бизнес-анализ и рекомендации</span>'+
  '<span class="sg-work-item-foot"><time datetime="2026-11-22T05:00:00+00:00">22.11.2026</time></span></span>'+
  '<span class="sg-work-item-main"><b>Разбор вечерних записей, анализ и создание контент-плана для малого бизнеса</b>'+
  '<span class="sg-work-status sg-task-a11y-status sg-work-'+state+'">'+label+'</span>'+
  '<span class="sg-work-summary">Результат: планирование и рекомендации для владельца, без выдуманных публикаций</span></span></a></article>';
const taskMarkup=
  '<section class="sg-surface sg-work-board sg-task-compact" data-sg-work-board>'+
  '<div class="sg-work-toolbar"><h1>Задания</h1>'+
  '<a class="btn primary" href="/studio/products/'+company+'/create">＋ Создать</a></div>'+
  '<form class="sg-work-search sg-task-prototype-search" action="/studio/products/'+company+'/work" role="search">'+
  '<input type="hidden" name="tab" value="approval">'+
  '<label for="sg-work-q" class="sg-work-search-label">Поиск</label>'+
  '<div class="sg-task-search-field"><button class="sg-task-search-icon" type="submit" aria-label="Найти">⌕</button>'+
  '<input id="sg-work-q" placeholder="Найти задание" type="search"></div>'+
  '<details class="sg-task-filters"><summary aria-label="Дополнительные фильтры">☷ <span class="sg-task-filter-label">Фильтры</span></summary>'+
  '<div class="sg-task-filter-backdrop" aria-hidden="true"></div>'+
  '<div class="sg-task-filter-panel" aria-label="Фильтры"><div class="sg-task-sheet-head"><button type="button" class="sg-task-filter-close" aria-label="Закрыть фильтры"><span></span></button><h3 id="sg-task-filter-title">Фильтры</h3></div><div class="sg-task-sheet-body">'+
  '<fieldset class="sg-task-filter-group"><legend>Вид задания</legend><div class="sg-task-options"><label class="sg-task-option"><input type="radio" name="kind" value="all" checked><span>Все</span></label><label class="sg-task-option"><input type="radio" name="kind" value="business"><span>Бизнес-анализ</span></label></div></fieldset>'+
  '<fieldset class="sg-task-filter-group"><legend>Период</legend><div class="sg-task-options"><label class="sg-task-option"><input type="radio" name="period" value="all" checked><span>Всё время</span></label><label class="sg-task-option"><input type="radio" name="period" value="7"><span>7 дней</span></label></div></fieldset>'+
  '<fieldset class="sg-task-filter-group"><legend>Состояние</legend><div class="sg-task-options"><label class="sg-task-option"><input type="radio" name="state" value="all" checked><span>Любое</span></label><label class="sg-task-option"><input type="radio" name="state" value="failed"><span>Ошибка</span></label></div></fieldset>'+
  '</div><div class="sg-task-filter-actions"><a class="sg-task-chip-reset" href="#">Сбросить</a>'+
  '<button class="btn primary" type="submit">Показать</button></div></div></details></form>'+
  '<nav class="sg-work-tabs" aria-label="Фильтр заданий">'+
  '<a class="active" aria-current="page" href="#">Внимание <span class="sg-work-tab-count">9</span></a>'+
  '<a href="#">В работе <span class="sg-work-tab-count">15</span></a>'+
  '<a href="#">Готово <span class="sg-work-tab-count">32</span></a>'+
  '<a href="#">Все <span class="sg-work-tab-count">105</span></a></nav>'+
  '<button type="button" class="sg-work-update" data-sg-work-update hidden>Есть обновления. Показать</button>'+
  '<div class="sg-work-list">'+statuses.map((s,i)=>card(s[0],s[1],i)).join("")+'</div>'+
  '<nav class="sg-work-pagination" aria-label="Страницы заданий">'+
  '<span class="sg-work-page-summary">Показано 1–5 из 105</span>'+
  '<div class="sg-work-page-links"><a href="#">← Назад</a><span>Страница 1 из 21</span>'+
  '<a href="#">Вперёд →</a></div></nav></section>';

const notice='<details class="sg-notifications" data-sg-notifications data-feed-url="/studio/products/'+company+'/activity.json">'+
  '<summary aria-label="Уведомления"><span aria-hidden="true">🔔</span></summary>'+
  '<div class="sg-notify-popover"><strong>Требует внимания</strong>'+
  '<button class="sg-notify-read" type="button">Прочитать все</button>'+
  '<div data-sg-notify-list></div>'+
  '<a class="sg-notify-all" href="#">Все задания</a></div></details>';
const rail='<aside class="rail" id="rail">'+
  '<div class="rail-head"><h2>Задание</h2><span>Быстрый просмотр</span></div>'+
  '<section class="sg-work-preview" data-sg-work-preview><p data-sg-preview-hint>Выберите задание</p>'+
  '<span data-sg-preview-announcement role="status" aria-live="polite"></span>'+
  '<div id="sgWorkPreviewDetail" data-sg-preview-detail hidden>'+
  '<span data-sg-preview-kind></span><h3 data-sg-preview-title></h3>'+
  '<span data-sg-preview-status></span><p data-sg-preview-summary></p>'+
  '<p data-sg-preview-date></p><div class="sg-work-preview-extra" hidden></div><a class="btn blue" data-sg-preview-link href="#">Открыть задание</a>'+
  '</div></section></aside>';

function render(theme){
  let h=v4.replace(/<script\b[^>]*>[\s\S]*?<\/script>/g,"");
  h=h.replace('<html lang="ru">','<html lang="ru" data-theme="'+theme+'">');
  h=h.replace('<body>','<body data-growth-design="v4">');
  h=h.replace(/<span class="chip"[^>]*>Демо · API не подключены<\/span>/,'');
  h=h.replace(/<button class="cmd-search" id="openSearch">[\s\S]*?<\/button>/,'');
  h=h.replace(/<button class="icon-btn" id="themeTop"[\s\S]*?<\/button>/,'');
  h=h.replace(/<button class="icon-btn" id="notifyBtn"[\s\S]*?<\/button>/,notice);
  h=h.replace('<main id="main" class="main" tabindex="-1"></main>',
    '<main id="main" class="main" tabindex="-1"><div class="route-content">'+taskMarkup+'</div></main>');
  h=h.replace('<aside class="rail" id="rail"></aside>',rail);
  h=h.replace('<nav class="mobile-nav" id="mobileNav"></nav>',
    '<nav class="mobile-nav" id="mobileNav">'+
    ['Главная','Создать','Задания','SEO','Материалы'].map(t=>'<button>'+t+'</button>').join("")+'</nav>');
  h=h.replace('</head>','<link rel="stylesheet" href="/tokens.css">'+
    '<link rel="stylesheet" href="/work.css">'+
    '<link rel="stylesheet" href="/soft.css">'+
    '<link rel="stylesheet" href="/adapter.css">'+
    '<style>@media(max-width:780px){.biz-switch{min-height:38px;max-width:min(33vw,165px)}'+
    '.biz-switch .avatar{display:none}.biz-switch>span:not(.avatar){display:block;min-width:0;max-width:100%}'+
    '.biz-switch strong{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'+
    '.biz-switch small{display:none}.biz-switch .icon{display:block}}</style></head>');
  return h.replace('</body>','<script src="/work.js"></script></body>');
}
const server=createServer((req,res)=>{
  const path=(req.url||"/").split("?")[0];
  const reply=(type,body)=>{
    res.writeHead(200,{"Content-Type":type,"Cache-Control":"no-store"});
    res.end(body);
  };
  if(Object.hasOwn(cssFiles,path))return reply("text/css",cssFiles[path]);
  if(path==="/work.js")return reply("application/javascript",workJs);
  if(path.endsWith("/activity.json"))return reply("application/json",'{"jobs":[],"notices":[]}');
  if(path.includes("/tasks/"))return reply("text/html",'<html lang="ru"><head><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/work.css"></head><body>'+notice+'<a class="sg-task-return" href="/studio/products/'+company+'/work">К заданиям</a><section data-sg-task="test"><div class="sg-work-results"><a href="/studio/products/'+company+'/materials/result">Реальный материал</a><a href="https://example.com/">Чужая ссылка</a></div><div class="sg-work-steps"><ol><li><span>Написание текста</span><b>Готово</b></li></ol></div><form><button>Платное действие</button></form></section><script src="/work.js"></script></body></html>');
  return reply("text/html",render(new URL(req.url||"/","http://test").searchParams.get("theme")||"light"));
});
await new Promise((resolve,reject)=>{
  server.once("error",reject);server.listen(0,"127.0.0.1",resolve);
});
const browser=await chromium.launch({
  headless:true,executablePath:process.env.SERVGO_CHROME_PATH||"/usr/bin/google-chrome"
});
const url="http://127.0.0.1:"+server.address().port+"/studio/products/"+company+"/work";

function luminance(rgb){
  const values=rgb.match(/\d*\.?\d+/g)?.map(Number);
  assert.ok(values && values.length>=3,"expected computed RGB: "+rgb);
  // Chrome can preserve CSS Color 4 values as color(srgb .8 .9 1)
  // instead of rgb(204, 230, 255). CSS color() channels are 0..1.
  const channels=values.slice(0,3).map(x=>rgb.startsWith("color(srgb")?x:x/255);
  assert.ok(channels.every(x=>x>=0&&x<=1),"invalid RGB channels: "+rgb);
  const c=channels.map(x=>x<=0.04045?x/12.92:((x+0.055)/1.055)**2.4);
  return 0.2126*c[0]+0.7152*c[1]+0.0722*c[2];
}
function contrast(a,b){const x=luminance(a),y=luminance(b);return (Math.max(x,y)+0.05)/(Math.min(x,y)+0.05);}
try{
  for(const theme of ["light","dark"]){
    for(const width of [320,360,390,768,1024,1081,1280]){
      const page=await browser.newPage({viewport:{width,height:780}});
      const errors=[];
      page.on("pageerror",e=>errors.push(e.message));
      await page.goto(url+"?theme="+theme);
      const layout=await page.evaluate(()=>{
        const rect=sel=>{const e=document.querySelector(sel);if(!e)return null;
          const r=e.getBoundingClientRect();return {x:r.x,right:r.right,width:r.width,height:r.height};};
        const css=sel=>{const el=document.querySelector(sel);const st=getComputedStyle(el);
          return {color:st.color,background:st.backgroundColor,minHeight:parseFloat(st.minHeight)||0};};
        return {
          width:innerWidth,pageWidth:document.documentElement.scrollWidth,
          work:rect(".sg-work-board"),toolbar:rect(".sg-work-toolbar"),
          button:rect(".sg-work-toolbar .btn"),search:rect("#sg-work-q"),
          filterToggle:rect(".sg-task-filters > summary"),
          filterOpen:document.querySelector(".sg-task-filters").open,
          firstRow:rect(".sg-work-list .sg-work-item"),
          card:rect(".sg-work-item"),header:rect(".topbar"),
          logo:rect(".topbar .crumbs"),actions:rect(".topbar .top-actions"),
          tabScroll:document.querySelector(".sg-work-tabs").scrollWidth >
            document.querySelector(".sg-work-tabs").clientWidth,
          heading:css(".sg-work-toolbar h1"),
          active:css(".sg-work-tabs a.active"),
          summary:css(".sg-work-summary"),
          date:css(".sg-work-item-foot"),
          cardColor:css(".sg-work-item"),
        };
      });
      // Exercise the same block classes used by Whiteboard, VK, profile and forms.
      const notices=await page.evaluate(()=>{
        const wrapper=document.createElement("div");
        wrapper.innerHTML='<p class="sg-warning" role="status" style="border-radius:999px;font-weight:750"><strong>Ожидание API</strong><br>Длинное предупреждение '+("домен".repeat(80))+'</p>'+
          '<div class="sg-notice" role="alert">Ошибка подключения</div>'+
          '<p class="sg-warning" hidden>Скрытое сообщение</p>'+
          '<span class="sg-warning" style="border-radius:999px">1</span>';
        document.querySelector(".route-content").append(wrapper);
        const read=e=>{const s=getComputedStyle(e);return {radius:s.borderTopLeftRadius,weight:s.fontWeight,
          color:s.color,background:s.backgroundColor,accent:s.borderInlineStartColor,
          display:s.display,width:e.clientWidth,scroll:e.scrollWidth};};
        const result={warning:read(wrapper.children[0]),error:read(wrapper.children[1]),
          hidden:read(wrapper.children[2]),badge:read(wrapper.children[3]),
          title:read(wrapper.querySelector("strong")),
          pageWidth:document.documentElement.scrollWidth,
          overflowing:[...document.querySelectorAll("body *")].filter(el=>{
            if(!el.getClientRects().length)return false;
            const r=el.getBoundingClientRect();
            // The tabs intentionally scroll internally. Report only
            // descendants escaping the viewport outside that scrollport.
            return !el.closest(".sg-work-tabs") && (r.right>innerWidth+1 || r.left< -1);
          }).slice(0,20).map(el=>{
            const r=el.getBoundingClientRect(),s=getComputedStyle(el);
            return {tag:el.tagName,cls:el.getAttribute("class"),left:r.left,right:r.right,width:r.width,
              scrollWidth:el.scrollWidth,minWidth:s.minWidth,position:s.position};
          })};
        wrapper.remove();
        return result;
      });
      assert.equal(notices.warning.radius,"10px");
      assert.equal(notices.warning.weight,"400");
      assert.ok(Number(notices.title.weight)>=600);
      assert.notEqual(notices.warning.accent,notices.error.accent);
      assert.equal(notices.hidden.display,"none");
      assert.equal(notices.badge.radius,"999px");
      assert.ok(notices.warning.scroll<=notices.warning.width+1);
      if(notices.pageWidth>width+1||layout.pageWidth>width+1){
        await page.screenshot({path:"../studio-resource-widgets-overflow-"+theme+"-"+width+".png",animations:"disabled",fullPage:true});
      }
      assert.ok(notices.pageWidth<=width+1,
        "document overflow with long notice "+theme+" "+width+": "+JSON.stringify({layout,notices}));
      assert.ok(contrast(notices.warning.color,notices.warning.background)>=4.5);
      assert.ok(contrast(notices.error.color,notices.error.background)>=4.5);
      assert.ok(layout.pageWidth<=width+1,
        "horizontal overflow "+theme+" "+width+": "+JSON.stringify({layout,overflowing:notices.overflowing}));
      for(const key of ["button","card","search","filterToggle"]){
        assert.ok(layout[key] && layout[key].x>=-1 && layout[key].right<=width+1,
          "clipped "+key+" at "+theme+" "+width+": "+JSON.stringify(layout[key]));
      }
      assert.equal(layout.filterOpen,false,"filters closed initially");
      assert.ok(layout.button.height>=44 && layout.search.height>=44 && layout.filterToggle.height>=44,
        "touch targets too small at "+width);
      const bg=layout.cardColor.background==="rgba(0, 0, 0, 0)"?
        (theme==="dark"?"rgb(23, 34, 55)":"rgb(255, 255, 255)"):layout.cardColor.background;
      assert.ok(contrast(layout.heading.color,bg)>=4.5,
        "low contrast Tasks heading "+theme+" "+width);
      assert.ok(contrast(layout.summary.color,bg)>=4.5,
        "low contrast summary "+theme+" "+width);
      assert.ok(contrast(layout.date.color,bg)>=4.5,
        "low contrast date "+theme+" "+width);
      const activeBg=layout.active.background==="rgba(0, 0, 0, 0)"?bg:layout.active.background;
      assert.ok(contrast(layout.active.color,activeBg)>=4.5,
        "low contrast active filter "+theme+" "+width);
      if(width<=780){
        assert.ok(layout.logo.right<=layout.actions.x+1,
          "floating header controls overlap "+theme+" "+width+
          ": "+JSON.stringify({logo:layout.logo,actions:layout.actions}));
      }
      const filterToggle=page.locator(".sg-task-filters > summary");
      await filterToggle.scrollIntoViewIfNeeded();
      const listDocumentTop=()=>page.locator(".sg-work-list .sg-work-item").first().evaluate(el=>el.getBoundingClientRect().top+scrollY);
      const beforeFilter=await listDocumentTop();
      await filterToggle.click();
      await page.locator("dialog.sg-task-modal[open]").waitFor();
      await page.waitForFunction(()=>Math.abs(new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42)<1);
      assert.equal(await page.locator(".sg-task-filters").getAttribute("open"),"");
      assert.ok(Math.abs((await listDocumentTop())-beforeFilter)<=2,
        "filter disclosure reflows task list "+theme+" "+width);
      assert.equal(await page.locator(".sg-task-filter-panel select").count(),0);
      assert.equal(await page.locator(".sg-task-filter-backdrop").isVisible(),true);
      const selectedStyle=await page.locator(".sg-task-option:has(input:checked) span").first().evaluate(el=>{
        const s=getComputedStyle(el);return {color:s.color,background:s.backgroundColor};
      });
      const hitboxes=await page.locator(".sg-task-option span").evaluateAll(nodes=>nodes.map(el=>{
        const r=el.getBoundingClientRect(),p=getComputedStyle(el,"::before");
        return {width:r.width-(parseFloat(p.left)||0)-(parseFloat(p.right)||0),
          height:r.height-(parseFloat(p.top)||0)-(parseFloat(p.bottom)||0)};
      }));
      assert.ok(hitboxes.every(r=>r.width>=43.5&&r.height>=43.5),"44px minimum hit area "+JSON.stringify(hitboxes));
      assert.ok(contrast(selectedStyle.color,selectedStyle.background)>=4.5,
        "low contrast selected filter "+theme+" "+width);
      for(const control of [".sg-task-option:has(input[name=period]) span",".sg-task-option:has(input[name=kind]) span",".sg-task-option:has(input[name=state]) span"]){
        const r=await page.locator(control).first().boundingBox();
        assert.ok(r && r.x>=-1 && r.x+r.width<=width+1 && Math.abs(r.height-40)<0.6,
          "filter clipped or larger than reference "+theme+" "+width+" "+control+" "+JSON.stringify(r));
      }
      assert.equal(await page.locator("dialog.sg-task-modal").evaluate(el=>el.matches(":modal")),true);
      assert.equal(await page.evaluate(()=>getComputedStyle(document.documentElement).overflowY),"hidden");
      const scrollBefore=await page.evaluate(()=>scrollY);
      await page.mouse.move(2,2);
      await page.mouse.wheel(0,200);
      await page.waitForTimeout(70);
      assert.equal(await page.evaluate(()=>scrollY),scrollBefore,"background must not scroll under modal");
      await page.locator(".sg-task-filter-close").focus();
      await page.keyboard.press("Tab");
      assert.equal(await page.locator("dialog.sg-task-modal").evaluate(el=>el.contains(document.activeElement)),true);
      await page.locator(".sg-task-option:has(input[value=failed]) span").click();
      assert.equal(await page.locator("input[name=state][value=failed]").isChecked(),true);
      await page.keyboard.press("Escape");
      await page.locator("dialog.sg-task-modal").waitFor({state:"hidden"});
      assert.equal(await page.locator("input[name=state][value=all]").isChecked(),true);
      assert.equal(await page.locator(".sg-task-filters").getAttribute("open"),null);
      assert.equal(await filterToggle.evaluate(el=>el===document.activeElement),true);
      assert.ok(Math.abs((await listDocumentTop())-beforeFilter)<=2,
        "filter disclosure moved task rows "+theme+" "+width);
      assert.equal(await page.locator(".sg-task-filter-panel").isVisible(),false);
      assert.equal(await page.locator("html.sg-task-sheet-open").count(),0,"unlock document on close");
      assert.equal(await page.locator("[data-sg-task-peek]").count(),0,"compact rows have a single action");
      if(width>1080){
        const row=page.locator(".sg-work-item").first();
        const originalUrl=page.url();
        await row.click();
        await page.locator(".sg-work-preview-extra a").first().waitFor();
        assert.equal(page.url(),originalUrl,"desktop preview keeps task list");
        assert.equal(await row.getAttribute("aria-current"),"true");
        assert.match(await page.locator(".sg-work-preview-extra").innerText(),/Реальный материал/);
        assert.equal(await page.locator(".sg-work-preview-extra a").count(),1);
        assert.equal(await page.locator(".sg-work-preview-extra form").count(),0);
        await page.locator(".sg-work-preview-extra summary").click();
        assert.match(await page.locator(".sg-work-preview-extra details").innerText(),/Написание текста — Готово/);
        assert.ok((await page.locator("[data-sg-preview-link]").getAttribute("href")).endsWith("/tasks/0"));
      }
      if(width===390){
        await filterToggle.click();
        const handle=page.locator(".sg-task-filter-close");
        await handle.waitFor();
        await page.waitForFunction(()=>Math.abs(new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42)<1);
        let r=await handle.boundingBox();
        await page.mouse.move(r.x+r.width/2,r.y+10);
        await page.mouse.down();
        await page.mouse.move(r.x+r.width/2,r.y+55,{steps:5});
        const motion=await page.locator(".sg-task-filter-panel").evaluate(el=>new DOMMatrixReadOnly(getComputedStyle(el).transform).m42);
        assert.ok(motion>=40&&motion<=50,"sheet must track pointer, got "+motion);
        await page.waitForTimeout(140);
        await page.mouse.up();
        await page.waitForFunction(()=>Math.abs(new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42)<1);
        assert.equal(await page.locator("dialog.sg-task-modal").isVisible(),true,"slow short drag snaps back");
        r=await handle.boundingBox();
        await page.mouse.move(r.x+r.width/2,r.y+10);
        await page.mouse.down();
        await page.mouse.move(r.x+r.width/2,r.y+260,{steps:5});
        await page.mouse.up();
        await page.locator("dialog.sg-task-modal").waitFor({state:"hidden"});
        assert.equal(await page.locator(".sg-task-filters").getAttribute("open"),null);
        // Exercise actual touch pointer events too, not only a mouse drag.
        const touch=await page.context().newCDPSession(page);
        try{
          await touch.send("Emulation.setTouchEmulationEnabled",{enabled:true,maxTouchPoints:1});
          await filterToggle.click();
          await page.locator("dialog.sg-task-modal[open]").waitFor();
          await page.waitForFunction(()=>Math.abs(new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42)<1);
          const t=await handle.boundingBox();
          const x=Math.round(t.x+t.width/2),y=Math.round(t.y+10);
          const send=(type,dy=0)=>touch.send("Input.dispatchTouchEvent",{type,touchPoints:type==="touchEnd"||type==="touchCancel"?[]:[{x,y:y+dy,id:1}]});
          await send("touchStart");
          await send("touchMove",25);
          await send("touchMove",70);
          await page.waitForFunction(()=>new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42>55);
          await send("touchCancel");
          await page.waitForFunction(()=>Math.abs(new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42)<1);
          assert.equal(await page.locator("dialog.sg-task-modal").isVisible(),true,"cancelled touch must restore the drawer");
          const sheetHeight=await page.locator(".sg-task-filter-panel").evaluate(el=>el.getBoundingClientRect().height);
          await send("touchStart");
          for(const dy of [25,75,150,Math.ceil(sheetHeight*.55)])await send("touchMove",dy);
          await send("touchEnd");
          await page.locator("dialog.sg-task-modal").waitFor({state:"hidden"});
          assert.equal(await page.locator("html.sg-task-sheet-open").count(),0);
          // Catch a closing drawer while it is still visible. A new drag
          // must begin at its current position instead of its original origin.
          await filterToggle.click();
          await page.locator("dialog.sg-task-modal[open]").waitFor();
          await page.waitForFunction(()=>Math.abs(new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42)<1);
          // Real touch drag/cancel/dismiss was exercised above. For the
          // velocity and interruption probe use a controlled event clock,
          // without network timing affecting the release velocity.
          const interrupted=await page.evaluate(async()=>{
            const h=document.querySelector(".sg-task-filter-close"),s=document.querySelector(".sg-task-filter-panel");
            const offset=()=>new DOMMatrixReadOnly(getComputedStyle(s).transform).m42;
            const r=h.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+10;
            const startTime=performance.now();
            const event=(type,id,cy,t)=>{
              const e=new PointerEvent(type,{bubbles:true,pointerId:id,pointerType:"touch",isPrimary:true,button:0,clientX:x,clientY:cy});
              Object.defineProperty(e,"timeStamp",{value:t});
              return e;
            };
            const capture=h.setPointerCapture;
            h.setPointerCapture=()=>{};
            try{
              h.dispatchEvent(event("pointerdown",998,y,startTime));
              h.dispatchEvent(event("pointermove",998,y+30,startTime+15));
              h.dispatchEvent(event("pointermove",998,y+65,startTime+30));
              h.dispatchEvent(event("pointerup",998,y+65,startTime+31));
              // Distance is below the 40% threshold. Only release velocity
              // should start dismissal. Wait for motion beyond the finger.
              const deadline=performance.now()+250;
              while(offset()<95&&performance.now()<deadline)
                await new Promise(resolve=>requestAnimationFrame(resolve));
              const before=offset();
              if(before<95||!s.closest("dialog").open)throw Error("short fast flick failed: "+before);
              const cy=h.getBoundingClientRect().y+10,t=performance.now();
              h.dispatchEvent(event("pointerdown",999,cy,t));
              const caught=offset();
              h.dispatchEvent(event("pointermove",999,cy-60,t+16));
              const moved=offset();
              h.dispatchEvent(event("pointercancel",999,cy-60,t+17));
              return {before,caught,moved};
            }finally{h.setPointerCapture=capture;}
          });
          assert.ok(Math.abs(interrupted.before-interrupted.caught)<2,"catch must not jump "+JSON.stringify(interrupted));
          assert.ok(Math.abs(interrupted.caught-interrupted.moved-60)<2,"caught sheet must track finger");
          await page.waitForFunction(()=>Math.abs(new DOMMatrixReadOnly(getComputedStyle(document.querySelector(".sg-task-filter-panel")).transform).m42)<1);
          assert.equal(await page.locator("dialog.sg-task-modal").isVisible(),true);
          await page.emulateMedia({reducedMotion:"reduce"});
          await page.keyboard.press("Escape");
          await page.locator("dialog.sg-task-modal").waitFor({state:"hidden"});
          await page.emulateMedia({reducedMotion:"no-preference"});
        }finally{
          await touch.send("Emulation.setTouchEmulationEnabled",{enabled:false});
          await touch.detach();
        }
        const row=page.locator(".sg-work-item").last();
        const originalUrl=page.url();
        await row.scrollIntoViewIfNeeded();
        await row.click();
        await page.waitForURL("**/tasks/4");
        const back=page.locator(".sg-task-return");
        assert.equal(await back.getAttribute("href"),new URL(originalUrl).pathname+new URL(originalUrl).search);
        const saved=await page.evaluate(key=>JSON.parse(sessionStorage.getItem(key)), "servgo.tasks.return:/studio/products/"+company);
        assert.equal(saved.task,"/studio/products/"+company+"/tasks/4");
        await back.click();
        await page.waitForURL(originalUrl);
        await page.waitForFunction(()=>document.activeElement?.matches(".sg-work-item"));
        assert.ok(Math.abs(await page.evaluate(()=>scrollY)-saved.y)<=4,"restore mobile list scroll");
        assert.ok((await page.locator(":focus").getAttribute("href")).endsWith("/tasks/4"));
      }
      if(width===320||width===1280){
        await page.screenshot({path:resolve("../studio-resource-widgets-tasks-"+theme+"-"+width+".png"),
          fullPage:true});
      }
      // The floating bell's popup must not revert to light-only action ink.
      await page.locator(".top-actions .sg-notifications > summary").click();
      const notificationContrast=await page.evaluate(()=>{
        const bg=getComputedStyle(document.querySelector(".sg-notify-popover")).backgroundColor;
        return ["sg-notify-all","sg-notify-read"].map(cl=>({
          label:cl,ink:getComputedStyle(document.querySelector("."+cl)).color,bg,
          height:document.querySelector("."+cl).getBoundingClientRect().height
        }));
      });
      for(const n of notificationContrast){
        assert.ok(contrast(n.ink,n.bg)>=4.5,
          "floating notification contrast "+theme+" "+width+" "+JSON.stringify(n));
      }
      assert.ok(notificationContrast[1].height>=44,"notification touch target");
      assert.deepEqual(errors,[],"no page exceptions "+theme+" "+width);
      await page.close();
    }
  }
}finally{
  await browser.close();
  await new Promise(resolve=>server.close(resolve));
}
console.log("Tasks v4 theme and layout: 320/360/390/768/1024/1081/1280 light and dark OK");
