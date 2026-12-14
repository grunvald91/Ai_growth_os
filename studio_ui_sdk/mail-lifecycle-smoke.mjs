// Isolated browser regression using actual dispatcher JS/CSS and mock Mail HTTP.
// No production credentials, external requests, AI generation or SMTP.
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile} from "node:fs/promises";
import {resolve} from "node:path";
import {chromium} from "playwright";
import {expect} from "playwright/test";

const assets = {};
for (const file of ["dispatcher.js","dispatcher.css","resource-widgets.js","resource-widgets.css","ui-sdk-pilot.bundle.js"]) {
  assets[file] = await readFile(resolve("../app/api/dispatcher_assets",file));
}
assets["dispatcher.js"] = Buffer.concat([await readFile(resolve("../app/api/assets/studio-network.js")), Buffer.from("\n"), assets["dispatcher.js"]]);
const cid="a".repeat(32), rid="b".repeat(32), jid="c".repeat(32);
const hostile="<img src=x onerror=alert(1)>";
const body="A sufficiently long private fixture letter for this organization.";
const chip=(label,capability,params)=>({label,capability,params});
const msg=(id,blocks)=>({id,role:"assistant",text:"",blocks});
const campaign=msg("campaign",[{type:"mail_campaign",campaign_id:cid},
  {type:"chips",items:[chip("Открыть поручение","show_mail_preparation",{campaign_id:cid,request_id:rid})]}]);
const drafts=msg("drafts",[{type:"mail_drafts",campaign_id:cid,request_id:rid}]);
const initial=msg("initial",[{type:"chips",items:[
  chip("Открыть кампанию","open_mail_campaign",{campaign_id:cid}),
  chip("Проверить поиск","show_mail_search",{job_id:jid})]}]);
let history=[initial];
function html(){
  const state=JSON.stringify({conversation_id:'fixture-mail-thread',storage_scope:'fixture-account',messages:history,hints:[],workflows:[]}).replace(/</g,"\\u003c");
  return '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/dispatcher.css"><link rel="stylesheet" href="/resource-widgets.css"></head><body>'+
    '<section class="dp-home" data-api="/fake" data-voice-url=""><div id="dp-feed" class="dp-feed"></div><div id="dp-chips"></div>'+
    '<form id="dp-form"><textarea id="dp-input"></textarea><button id="dp-send" type="submit">Отправить</button></form>'+
    '<button id="dp-new" type="button">Новая тема</button><button id="dp-mic" type="button" hidden>Голос</button>'+
    '<div id="dp-live" hidden><span id="dp-live-label"></span><p id="dp-live-text"></p></div><p id="dp-voice-note" hidden></p></section>'+
    '<script type="application/json" id="dp-state">'+state+'</script><script src="/dispatcher.js"></script><script src="/resource-widgets.js"></script></body></html>';
}
const server=createServer((req,res)=>{
  const path=new URL(req.url,"http://localhost").pathname;
  const file=path.split("/").pop();
  if(assets[file]){res.writeHead(200,{"content-type":file.endsWith(".css")?"text/css":"application/javascript"});res.end(assets[file]);}
  else if(path==="/"){res.writeHead(200,{"content-type":"text/html"});res.end(html());}
  else {res.writeHead(404);res.end();}
});
await new Promise((ok,fail)=>{server.once("error",fail);server.listen(0,"127.0.0.1",ok);});
const origin="http://127.0.0.1:"+server.address().port;
const browser=await chromium.launch({headless:true,executablePath:process.env.SERVGO_CHROME_PATH||"/usr/bin/google-chrome"});
try {
 for(const width of [390,1280]){
  history=[initial];
  let rows=[1,2,3].map((n)=>({id:"r"+n,company:n===1?hostile:"Компания "+n,status:"review",subject:"Тема "+n,body,revision:String(n).repeat(64)}));
  let status="draft",receipt=null,launches=0,paused=0,edits=0,individual=0,batches=0,loseResponse=true,stalePause=false;
  let acceptDialog=true,errors=[],requests=[],violations=[];
  const page=await browser.newPage({viewport:{width,height:844},isMobile:width===390,hasTouch:width===390});
  page.on("pageerror",e=>errors.push(e.message));
  page.on("dialog",async d=>{if(d.type()!=="confirm"){errors.push(d.message());await d.dismiss();}else if(acceptDialog) await d.accept();else await d.dismiss();});
  await page.route("**/*",async route=>{
   const req=route.request(), url=new URL(req.url());
   if(url.origin!==origin){violations.push(req.url());return route.abort();}
   if(!url.pathname.startsWith("/fake/"))return route.continue();
   const method=req.method(), data=method==="POST"?req.postDataJSON():null, path=url.pathname.slice(5);
   requests.push({path,method,data});
   const reply=(json,status=200)=>route.fulfill({status,json});
   if(path==="/messages"){
    const c=data.chip;
    if(c.capability==="open_mail_campaign"){assert.equal(c.params.campaign_id,cid);history.push(campaign);return reply({messages:[campaign],hints:[]});}
    if(c.capability==="show_mail_preparation"){assert.deepEqual(c.params,{campaign_id:cid,request_id:rid});history.push(drafts);return reply({messages:[drafts],hints:[]});}
    if(c.capability==="show_mail_search"){assert.equal(c.params.job_id,jid);const result=msg("search",[{type:"chips",items:[chip("Возобновить этот поиск","resume_mail_search",{job_id:jid})]}]);history.push(result);return reply({messages:[result],hints:[]});}
    if(c.capability==="resume_mail_search"){assert.equal(c.params.job_id,jid);const result=msg("resume",[{type:"confirm",confirmation_id:"resume-test",title:"Возобновить существующий поиск Mail?",details:["Сохранённые результаты остаются"],paid:true,confirm_label:"Возобновить поиск",state:"pending"}]);history.push(result);return reply({messages:[result],hints:[]});}
    throw Error("Unexpected capability "+c.capability);
   }
   if(path==="/confirm"){assert.equal(data.confirmation_id,"resume-test");assert.equal(data.accept,true);return reply({messages:[msg("resumed",[{type:"text",text:"Поиск возобновлён"}])],hints:[]});}
   assert.equal(method==="POST"?data.campaign_id:url.searchParams.get("campaign_id"),cid);
   if(path==="/mail-drafts"){assert.equal(url.searchParams.get("request_id"),rid);return reply({campaign_id:cid,request_id:rid,editable:status==="draft"||status==="paused",drafts:rows.filter(r=>["review","approved"].includes(r.status))});}
   if(path==="/mail-drafts/edit"){
    assert.equal(data.request_id,rid);const r=rows.find(r=>r.id===data.recipient_id);assert.equal(data.revision,r.revision);
    r.subject=data.subject;r.body=data.body;r.revision="d".repeat(64);r.status="review";edits++;
    return reply({saved:true,status:"review"});
   }
   if(path==="/mail-drafts/approve"||path==="/mail-drafts/approve-batch"){
    assert.equal(data.request_id,rid);const selections=data.selections||[data];
    for(const item of selections){const r=rows.find(r=>r.id===item.recipient_id);assert.equal(r.revision,item.revision);assert.equal(r.status,"review");r.status="approved";}
    if(data.selections){batches++;assert.equal(selections.length,2);return reply({approved:2,status:"approved"});}
    individual++;return reply({approved:true,status:"approved"});
   }
   if(path==="/mail-campaign-status"){
    const counts={};for(const r of rows)counts[r.status]=(counts[r.status]||0)+1;
    return reply({campaign_id:cid,name:"Кампания "+hostile,status,not_before:"",revision:"e".repeat(64),automation_enabled:true,worker_alive:true,total:3,status_counts:counts,smtp_accepted:counts.accepted||0,replies:0,interested:0,delivery_unknown:0});
   }
   if(path==="/mail-launch"&&method==="GET"){
    const approved=rows.filter(r=>r.status==="approved");
    return reply({campaign_id:cid,name:"Кампания",status,approved:approved.length,eligible:["draft","paused"].includes(status)&&approved.length>0&&!rows.some(r=>r.status==="review"),sender:"sender@example.org",automation_enabled:true,worker_alive:true,fingerprint:"f".repeat(64),recipients:approved.map(r=>({company:r.company,subject:r.subject,email:r.id+"@example.org"}))});
   }
   if(path==="/mail-launch"&&method==="POST"){
    assert.equal(data.legal_basis_confirmed,true);assert.equal(data.fingerprint,"f".repeat(64));assert.match(data.request_id,/^[0-9a-f]{32}$/);
    assert.ok(["draft","paused"].includes(status));launches++;
    receipt={campaign_id:cid,request_id:data.request_id,approved:rows.filter(r=>r.status==="approved").length,launched:true};
    status="running";if(loseResponse){loseResponse=false;return route.abort();}
    return reply(receipt);
   }
   if(path==="/mail-launch/result"){assert.equal(url.searchParams.get("request_id"),receipt.request_id);return reply({found:true,...receipt});}
   if(path==="/mail-campaign-pause"){assert.equal(data.revision,"e".repeat(64));if(stalePause){stalePause=false;return reply({detail:"Состояние изменилось"},409);}status="paused";paused++;return reply({campaign_id:cid,status});}
   throw Error("Unexpected API "+path);
  });
  await page.goto(origin,{waitUntil:"networkidle"});
  await page.getByRole("button",{name:"Открыть кампанию",exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector(".dp-home").classList.contains("busy"));
  await page.getByRole("button",{name:"Открыть поручение",exact:true}).click();
  const editor=page.locator('[data-id="drafts"]');
  const panel=page.locator('[data-id="campaign"]');
  await expect(editor).toBeVisible();
  const b=(name)=>editor.getByRole("button",{name,exact:true});
  await b("Открыть готовые письма").click();
  await expect(editor.getByLabel("Текст письма")).toHaveValue(body);
  assert.equal(await editor.locator("img").count(),0);
  await editor.getByLabel("Тема",{exact:true}).fill("Исправленная тема");
  await expect(b("Согласовать письмо")).toBeDisabled();
  await b("Сохранить черновик").click();
  await expect(b("Согласовать письмо")).toBeEnabled();
  assert.equal(edits,1);
  acceptDialog=false;
  await b("Согласовать письмо").click();assert.equal(individual,0);
  acceptDialog=true;
  await b("Согласовать письмо").click();
  await expect(b("Согласовать письмо")).toBeDisabled();
  await expect(editor.getByLabel("Выберите письмо").locator("option").first()).toContainText("согласовано");
  const selector=editor.getByLabel("Выберите письмо");
  await selector.selectOption("1");
  await editor.getByLabel("Включить просмотренное письмо в список согласования").check();
  await selector.selectOption("2");
  await editor.getByLabel("Включить просмотренное письмо в список согласования").check();
  await expect(editor.getByText("Выбрано: 2.",{exact:false})).toBeVisible();
  await b("Согласовать выбранные письма").click();
  await expect(selector.locator("option").nth(2)).toContainText("согласовано");
  assert.equal(individual,1);assert.equal(batches,1);assert.equal(launches,0);
  const pb=(name)=>panel.getByRole("button",{name,exact:true});
  await pb("Подготовить запуск или возобновление").click();
  const start=pb("Запустить кампанию");
  await expect(start).toBeDisabled();
  await panel.getByLabel("Подтверждаю законное основание связи со всеми указанными адресатами").check();
  acceptDialog=false;await start.click();assert.equal(launches,0);acceptDialog=true;
  await start.click();
  await expect(pb("Проверить квитанцию запуска")).toBeVisible();
  assert.equal(launches,1);
  assert.equal(await page.evaluate(()=>JSON.stringify(sessionStorage).includes("example.org")),false);
  await page.reload({waitUntil:"networkidle"});
  await expect(pb("Проверить квитанцию запуска")).toBeVisible();
  await pb("Проверить квитанцию запуска").click();
  await expect(panel.getByText("Mail подтвердил запуск кампании:",{exact:false})).toBeVisible();
  assert.equal(launches,1);
  await b("Проверить квитанцию запуска").click();
  await expect(editor.getByText("Квитанция уже проверена в другой карточке.",{exact:false})).toBeVisible();
  await pb("Обновить статистику кампании").click();
  await expect(pb("Приостановить рассылку")).toBeVisible();
  stalePause=true;await pb("Приостановить рассылку").click();
  await expect(panel.getByText("Приостановка не подтверждена.",{exact:false})).toBeVisible();
  assert.equal(paused,0);
  await pb("Обновить статистику кампании").click();
  await pb("Приостановить рассылку").click();
  await expect(panel.getByText("Кампания "+hostile+" — Приостановлена",{exact:true})).toBeVisible();
  assert.equal(paused,1);
  rows[0].status="accepted";
  await pb("Подготовить запуск или возобновление").click();
  await expect(pb("Возобновить кампанию")).toBeDisabled();
  await panel.getByLabel("Подтверждаю законное основание связи со всеми указанными адресатами").check();
  await pb("Возобновить кампанию").click();
  await expect(panel.getByText("Mail подтвердил запуск кампании: 2",{exact:false})).toBeVisible();
  assert.equal(launches,2);assert.equal(receipt.approved,2);
  await page.getByRole("button",{name:"Проверить поиск",exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector(".dp-home").classList.contains("busy"));
  await page.getByRole("button",{name:"Возобновить этот поиск",exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector(".dp-home").classList.contains("busy"));
  await page.getByRole("button",{name:"Возобновить поиск",exact:true}).click();
  await expect(page.getByText("Поиск возобновлён",{exact:true})).toBeVisible();
  assert.equal(await page.locator("img").count(),0);
  assert.deepEqual(errors,[]);assert.deepEqual(violations,[]);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth+1),true);
  await page.close();
 }
 console.log("Mail browser lifecycle: private editing, batch and individual approval, explicit launch, lost receipt reload, stale pause, resume, search recovery, mobile and desktop OK");
} finally {
 await browser.close();
 await new Promise(ok=>server.close(ok));
}
