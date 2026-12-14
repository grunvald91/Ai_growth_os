// Real dispatcher renderer; isolated mock API, no microphone/provider or production writes.
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile} from "node:fs/promises";
import {resolve} from "node:path";
import {chromium} from "playwright";
import {expect} from "playwright/test";
const assets={};
for(const file of ["dispatcher.js","dispatcher.css","resource-widgets.js","resource-widgets.css","ui-sdk-pilot.bundle.js"])
  assets[file]=await readFile(resolve("../app/api/dispatcher_assets",file));
assets["dispatcher.js"]=Buffer.concat([await readFile(resolve("../app/api/assets/studio-network.js")),Buffer.from("\n"),assets["dispatcher.js"]]);
const form={id:"contact",seq:1,role:"assistant",text:"Новый клиент",blocks:[{type:"new_booking_contact"}]};
const card=(revision,state="pending")=>({id:"booking",seq:2,role:"assistant",text:"Запись",
  blocks:[{type:"confirm",confirmation_id:"booking-test",title:"Создать запись клиента?",
    details:["Клиент: Тест","Дата и время: "+(revision?"15:30":"12:00")],state,revision,
    confirm_label:"Записать клиента",cancel_label:"Отмена",paid:false}]});
const html=()=>`<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/dispatcher.css"><link rel="stylesheet" href="/resource-widgets.css"></head><body>
<section class="dp-home" data-api="/fake" data-voice-url=""><div id="dp-feed" class="dp-feed"></div><div id="dp-chips"></div><form id="dp-form"><textarea id="dp-input"></textarea><button id="dp-send" type="submit">Отправить</button></form><button id="dp-new">Новая тема</button><button id="dp-mic" hidden>Голос</button><div id="dp-live" hidden><span id="dp-live-label"></span><p id="dp-live-text"></p></div><p id="dp-voice-note" hidden></p></section>
<script type="application/json" id="dp-state">${JSON.stringify({conversation_id:'fixture-booking-thread',storage_scope:'fixture-account',messages:[form],hints:[],workflows:[],booking_ready:true})}</script><script src="/dispatcher.js"></script><script src="/resource-widgets.js"></script></body></html>`;
const server=createServer((req,res)=>{
  const p=new URL(req.url,"http://localhost").pathname, file=p.split("/").pop();
  if(assets[file]){res.writeHead(200,{"content-type":file.endsWith(".css")?"text/css":"application/javascript"});res.end(assets[file]);}
  else if(p==="/"){res.writeHead(200,{"content-type":"text/html"});res.end(html());}
  else {res.writeHead(404);res.end();}
});
await new Promise((ok,fail)=>{server.once("error",fail);server.listen(0,"127.0.0.1",ok);});
const origin="http://127.0.0.1:"+server.address().port;
const browser=await chromium.launch({headless:true,executablePath:process.env.SERVGO_CHROME_PATH||"/usr/bin/google-chrome"});
try{
 for(const width of [390,1280]){
  let saves=0,confirmations=0,errors=[],requests=[];
  const page=await browser.newPage({viewport:{width,height:844},isMobile:width===390,hasTouch:width===390});
  page.on("pageerror",e=>errors.push(e.message));
  page.on("dialog",d=>d.accept());
  await page.route("**/*",async route=>{
    const req=route.request(),url=new URL(req.url());
    if(url.origin!==origin)return route.abort();
    if(!url.pathname.startsWith("/fake/"))return route.continue();
    const data=req.method()==="POST"?req.postDataJSON():null;
    requests.push({path:url.pathname,data});
    const reply=(json,status=200)=>route.fulfill({status,json});
    if(url.pathname==="/fake/booking-contacts/new"){
      saves++;
      assert.deepEqual(data,{name:"Тест",phone:"+79991112233"});
      return reply({contact_key:"m:3"});
    }
    if(url.pathname==="/fake/messages"){
      assert.ok(!JSON.stringify(data).includes("79991112233"));
      if(data.chip){
        assert.equal(data.chip.capability,"find_booking_options");
        assert.deepEqual(data.chip.params,{contact_key:"m:3"});
        return reply({messages:[card(0)],hints:[]});
      }
      assert.equal(data.text,"Лучше в 15:30");
      return reply({messages:[card(1),{id:"edited",seq:3,role:"assistant",text:"Параметры обновлены",intent:"edit_card",blocks:[{type:"text",text:"Параметры обновлены"}]}],hints:[]});
    }
    if(url.pathname==="/fake/confirm"){
      assert.equal(data.revision,1);
      assert.equal(data.confirmation_id,"booking-test");
      assert.equal(data.via,"button");
      assert.equal(data.accept,true);
      confirmations++;
      return reply({messages:[card(1,"confirmed"),{id:"receipt",seq:4,role:"assistant",text:"Запись №8 создана",blocks:[{type:"text",text:"Запись №8 создана"}]}],hints:[]});
    }
    return reply({messages:[],hints:[]});
  });
  await page.goto(origin,{waitUntil:"networkidle"});
  await page.locator("#dp-chips").getByRole("button",{name:"Записать клиента",exact:true}).click();
  assert.equal(await page.locator("#dp-input").inputValue(),"Найди клиента ");
  assert.equal(requests.filter(r=>r.path==="/fake/messages").length,0);
  await page.locator("#dp-input").fill("");
  const panel=page.locator('[data-sg-resource-widget="new_booking_contact"]');
  await panel.locator('input[type="text"]').fill("Тест");
  await panel.locator('input[type="tel"]').fill("+79991112233");
  await panel.getByRole("button",{name:"Сохранить клиента в CRM"}).click();
  await expect(panel.getByText("Контакт сохранён. Запись ещё не создана.")).toBeVisible();
  assert.equal(await panel.locator('input[type="tel"]').inputValue(),"");
  await panel.getByRole("button",{name:"Подобрать услугу и время"}).click();
  await expect(page.getByText("Дата и время: 12:00",{exact:true})).toBeVisible();
  await page.waitForFunction(()=>!document.querySelector(".dp-home").classList.contains("busy"));
  await page.locator("#dp-input").fill("Лучше в 15:30");
  await page.locator("#dp-send").click();
  await expect(page.getByText("Дата и время: 15:30",{exact:true})).toBeVisible();
  assert.equal(await page.getByText("Дата и время: 12:00",{exact:true}).count(),0);
  assert.equal(await page.locator(".dp-booking-confirm").getByRole("button",{name:"Записать клиента",exact:true}).count(),1);
  assert.equal(confirmations,0);
  await page.locator(".dp-booking-confirm").getByRole("button",{name:"Записать клиента",exact:true}).click();
  await expect(page.getByText("Запись №8 создана",{exact:true})).toBeVisible();
  assert.equal(saves,1);assert.equal(confirmations,1);assert.deepEqual(errors,[]);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),true);
  await page.close();
 }
 console.log("Booking browser lifecycle: private form, selected contact, revised card, explicit latest revision, mobile/desktop OK");
}finally{await browser.close();await new Promise(ok=>server.close(ok));}
