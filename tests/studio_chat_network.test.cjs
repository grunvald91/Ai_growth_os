const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const dispatch=fs.readFileSync('app/api/dispatcher_assets/dispatcher.js','utf8');
const chat=fs.readFileSync('app/api/ai_chat_assets/ai-chat.js','utf8');
function extract(source,name,async=false){
  const prefix='  '+(async?'async ':'')+'function '+name+'(';
  const start=source.indexOf(prefix);
  assert.notEqual(start,-1,name);
  const end=source.indexOf('\n  }',start);
  assert.notEqual(end,-1,name);
  return source.slice(start,end+4);
}
function deferred(){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};}
function dispatcher(){
  const calls=[],applied=[],notices=[];
  const h={AbortController,encodeURIComponent,Math,Number,
    state:{conversation_id:'thread-A'},document:{hidden:false},busy:false,
    root:{classList:{contains:()=>false},querySelectorAll:()=>[]},
    updatesRequest:null,updatesEpoch:0,updatesBlocked:false,resultCursor:0,workflowPollOffset:0,
    read(path,opts){const d=deferred();calls.push({path,signal:opts.signal,...d});return d.promise;},
    applyResult(data){applied.push(data);},notify(message){notices.push(message);}
  };
  vm.createContext(h);
  vm.runInContext(['cancelUpdates','advanceResultCursor','checkUpdates','post'].map(n=>extract(dispatch,n)).join('\n'),h);
  return {h,calls,applied,notices};
}
test('dispatcher has one poll in flight and acknowledges only applied result',async()=>{
  const {h,calls,applied}=dispatcher();
  const first=h.checkUpdates();h.checkUpdates();
  assert.equal(calls.length,1);assert.match(calls[0].path,/after_seq=0$/);
  calls[0].resolve({messages:[{seq:7,task_result:{status:'completed'}}]});await first;
  assert.equal(applied.length,1);
  const next=h.checkUpdates();assert.match(calls[1].path,/after_seq=7$/);
  calls[1].resolve({messages:[]});await next;
});
test('cancelled poll cannot overwrite new topic or advance cursor',async()=>{
  const {h,calls,applied}=dispatcher();
  const old=h.checkUpdates();h.cancelUpdates();h.state.conversation_id='thread-B';
  const next=h.checkUpdates();
  assert.equal(calls[0].signal.aborted,true);
  calls[0].resolve({messages:[{seq:99,task_result:{status:'completed'}}]});await old;
  assert.equal(applied.length,0);assert.equal(h.resultCursor,0);
  assert.match(calls[1].path,/conversation_id=thread-B/);
  calls[1].resolve({messages:[]});await next;
});
function chatHarness(){
  const calls=[],renders=[],toasts=[];
  const state={activeConversationId:null,activeStreamController:null,isSending:false,
    activeRequestId:null,conversationController:null,conversationLoading:false,messages:[],
    composerEpoch:0,uploadController:null,pendingAttachments:[],specialistId:null,
    listController:null,conversations:[],searchQuery:''};
  const h={AbortController,URLSearchParams,FormData,state,PRODUCT_ID:null,
    MAX_FILES_PER_MESSAGE:5,MAX_TOTAL_BYTES:20*1024*1024,ALLOWED_EXTENSIONS:new Set(['.txt']),IMAGE_EXTENSIONS:new Set(),
    el:{chatTitle:{textContent:''},composerInput:{value:''},
    uploadStatus:{hidden:true},fileInput:{value:''}},
    hideSelectionMenu(){},
    localStorage:{removeItem(){},setItem(){},getItem(){return ''}},
    pendingSpecialistKey:()=>'',activeConvStorageKey:()=>'',draftKey:()=>'',renderConversations(){},
    setSendingUI(value,id){state.isSending=value;state.activeRequestId=id;},clearQuote(){},
    renderPendingAttachments(){},renderMessages(){renders.push(state.messages.map(x=>x.id));},
    validateComposerCapabilities(){},getModel:()=>false,renderCatalog(){},scrollToBottom(){},
    autoResizeTextarea(){},renderSpecialistPicker(){},closeMobileDrawer(){},
    showToast(message){toasts.push(message);},
    apiFetch(path,opts){const d=deferred();calls.push({path,signal:opts.signal,...d});return d.promise;},
    consumeRequestStream(){throw Error('unexpected stream');}
  };
  vm.createContext(h);
  vm.runInContext(extract(chat,'invalidateComposerScope')+'\n'+extract(chat,'selectConversation',true)+'\n'+extract(chat,'startNewChat',true)+'\n'+extract(chat,'uploadFiles',true)+'\n'+extract(chat,'loadConversations',true),h);
  return {h,calls,renders,toasts};
}
function detail(id){return {conversation:{title:id},messages:[{id,role:'user'}]};}
test('late AI chat detail cannot replace selected conversation',async()=>{
  const {h,calls}=chatHarness();
  const a=h.selectConversation('A');const b=h.selectConversation('B');
  assert.equal(calls[0].signal.aborted,true);
  assert.equal(h.state.conversationLoading,true);
  calls[1].resolve(detail('B'));await b;calls[0].resolve(detail('A'));await a;
  assert.equal(h.el.chatTitle.textContent,'B');assert.equal(h.state.messages[0].id,'B');
  assert.equal(h.state.conversationLoading,false);
});
test('failed AI chat load stays blocked until explicit retry succeeds',async()=>{
  const {h,calls,toasts}=chatHarness();
  const pending=h.selectConversation('A');calls[0].reject(Error('offline'));await pending;
  assert.equal(h.state.conversationLoading,true);
  assert.equal(h.state.messages.length,0);assert.equal(toasts.length,1);
  const retry=h.selectConversation('A');calls[1].resolve(detail('A'));await retry;
  assert.equal(h.state.conversationLoading,false);
  assert.equal(h.state.messages[0].id,'A');
});
test('AI chat does not switch destination while submission awaits acknowledgement',async()=>{
  const {h,calls}=chatHarness();
  h.state.activeConversationId='A';h.state.isSending=true;h.state.activeRequestId=null;
  await h.selectConversation('B');await h.startNewChat();
  assert.equal(h.state.activeConversationId,'A');assert.equal(calls.length,0);
});

test('changing conversation invalidates attachment upload and voice scope',async()=>{
  const {h,calls}=chatHarness();
  const upload=new AbortController();
  h.state.uploadController=upload;
  h.state.pendingAttachments=[{id:'old'}];
  h.state.selectionDraftText='old quote';
  h.state.selectionDraftMessageId='old-message';
  const epoch=h.state.composerEpoch;
  const next=h.selectConversation('B');
  assert.equal(upload.signal.aborted,true);
  assert.equal(h.state.uploadController,null);
  assert.equal(h.state.composerEpoch,epoch+1);
  assert.equal(h.state.pendingAttachments.length,0);
  assert.equal(h.state.selectionDraftText,'');
  assert.equal(h.el.uploadStatus.hidden,true);
  calls[0].resolve(detail('B'));await next;
});

test('confirmed dispatcher scope conflict stops polling and stale writes',async()=>{
  const {h,calls,notices}=dispatcher();
  const pending=h.checkUpdates();
  calls[0].reject({status:409});await pending;
  assert.equal(h.updatesBlocked,true);
  assert.equal(notices.length,1);
  h.checkUpdates();assert.equal(calls.length,1);
  await assert.rejects(h.post('/messages',{}),/Разговор изменился/);
  await assert.rejects(h.post('/confirm',{}),/Разговор изменился/);
});
test('late upload response cannot attach a file in a different dialogue',async()=>{
  const {h,calls}=chatHarness();
  const file=new Blob(['fixture'],{type:'text/plain'});
  Object.defineProperty(file,'name',{value:'test.txt'});
  const pending=h.uploadFiles([file]);
  assert.equal(calls[0].path,'/files');
  const next=h.selectConversation('B');
  calls[0].resolve({id:'stale-file'});await pending;
  assert.equal(h.state.pendingAttachments.length,0);
  calls[1].resolve(detail('B'));await next;
  assert.equal(h.state.pendingAttachments.length,0);
});
test('failed history list refresh is not a successful empty history',async()=>{
  const {h,calls,toasts}=chatHarness();
  h.state.conversations=[{id:'existing'}];
  const pending=h.loadConversations();
  calls[0].reject(Error('offline'));
  assert.equal(await pending,false);
  assert.equal(h.state.conversations[0].id,'existing');
  assert.equal(toasts.length,1);
});

test('AI chat delegates key retention and acknowledgement to the scoped journal',async()=>{
  const calls=[];
  const h={journal:{begin:async(scope,payload,newKey)=>{calls.push(['begin',scope,payload.content]);return newKey();},
    finish:async(scope,key,error)=>calls.push(['finish',scope,key,error?.outcomeUnknown])},genClientKey:()=> 'stable-key'};
  vm.createContext(h);
  vm.runInContext(extract(chat,'writeKey',true)+'\n'+extract(chat,'finishWrite',true),h);
  const scope='send:conversation';
  const key=await h.writeKey(scope,{content:'test'});
  await h.finishWrite(scope,key,{outcomeUnknown:true});
  assert.equal(key,'stable-key');
  assert.deepEqual(calls,[['begin',scope,'test'],['finish',scope,'stable-key',true]]);
});
test('stream recovery uses only saved conversation data and replaces partial text',async()=>{
  const calls=[],updates=[];
  const h={state:{activeConversationId:'A',composerEpoch:1,messages:[{id:'m',status:'streaming',content:'partial'}]},
    apiFetch:async(path,options)=>{calls.push({path,options});return {messages:[{id:'m',request_id:'r',status:'completed',content:'complete'}]};},
    updateMessageInPlace:id=>updates.push(id)};
  vm.createContext(h);
  vm.runInContext(extract(chat,'refreshStreamSnapshot',true),h);
  await h.refreshStreamSnapshot('m','r','A');
  assert.equal(calls.length,1);
  assert.equal(calls[0].path,'/conversations/A');
  assert.equal(h.state.messages[0].content,'complete');
  assert.equal(h.state.messages[0].streamInterrupted,false);
  assert.equal(updates.length,1);
});
test('late stream snapshot cannot affect a different conversation',async()=>{
  const pending=deferred();
  const h={state:{activeConversationId:'A',composerEpoch:1,messages:[{id:'m',status:'streaming',content:'partial'}]},
    apiFetch:()=>pending.promise,updateMessageInPlace(){throw Error('stale update');}};
  vm.createContext(h);
  vm.runInContext(extract(chat,'refreshStreamSnapshot',true),h);
  const read=h.refreshStreamSnapshot('m','r','A');
  h.state.activeConversationId='B';h.state.composerEpoch++;
  pending.resolve({messages:[{id:'m',request_id:'r',status:'completed',content:'stale'}]});
  await read;
  assert.equal(h.state.messages[0].content,'partial');
});

test('opening history containing queued or active generation never executes a stream',async()=>{
  const {h,calls}=chatHarness();
  h.updateMessageInPlace=()=>{};
  const read=h.selectConversation('A');
  calls[0].resolve({conversation:{title:'A'},messages:[
    {id:'queued',role:'assistant',status:'pending',request_id:'r1'},
    {id:'active',role:'assistant',status:'streaming',request_id:'r2'}
  ]});
  await read;
  assert.equal(calls.length,1);
  assert.equal(h.state.messages[0].streamInterrupted,true);
  assert.equal(h.state.messages[1].streamInterrupted,true);
});

test('receipt reconciliation reads only and preserves a changed draft',async()=>{
  const calls=[],finished=[],toasts=[];
  const h={URLSearchParams,journal:{read:()=>({key:'stable'})},
    state:{activeConversationId:'A',composerEpoch:1,messages:[],pendingAttachments:[],quote:null},
    el:{chatTitle:{textContent:''},composerInput:{value:'new draft'}},
    apiFetch:async(path)=>{
      calls.push(path);
      if(path.includes('operation-receipt'))return {accepted:true,request_id:'r',assistant_message_id:'m',user_message_id:'u'};
      return {conversation:{title:'A'},messages:[{id:'u',role:'user',content:'old draft'},
        {id:'m',role:'assistant',request_id:'r',status:'pending'}]};
    },
    renderMessages(){},showToast:s=>toasts.push(s),
    localStorage:{removeItem(){throw Error('new draft must survive');}},
    finishWrite:async(...args)=>finished.push(args),autoResizeTextarea(){throw Error('draft changed');}
  };
  vm.createContext(h);
  vm.runInContext(extract(chat,'resolvePendingWrite',true),h);
  await h.resolvePendingWrite('send:A','A');
  assert.equal(calls.length,2);
  assert.match(calls[0],/operation-receipt\?client_key=stable$/);
  assert.equal(calls[1],'/conversations/A');
  assert.equal(h.el.composerInput.value,'new draft');
  assert.equal(h.state.messages[1].streamInterrupted,true);
  assert.deepEqual(finished,[['send:A','stable']]);
  assert.equal(toasts.length,1);
});

test('Create obtains its authorized conversation before assigning an operation scope',async()=>{
  const calls=[];
  const h={state:{},read:async path=>{calls.push(path);return {conversation_id:'thread-A',storage_scope:'account-A'};}};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'messageScope',true),h);
  assert.equal(await h.messageScope(),'send');
  assert.equal(await h.messageScope(),'send');
  assert.equal(h.state.storage_scope,'account-A');
  assert.deepEqual(calls,['/operation-scope']);
});
test('dispatcher recovery reads only and keeps marker until a linked response is available',async()=>{
  const calls=[],finished=[],applied=[];
  let receipt={accepted:true,messages:[{role:'user',id:'u'}]};
  const h={URLSearchParams,state:{conversation_id:'A'},
    read:async path=>{calls.push(path);return receipt;},
    applyResult:data=>applied.push(data),notify(){}};
  const journal={read:()=>({key:'stable'}),finish:async(...args)=>finished.push(args)};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'reconcileMessage',true),h);
  assert.equal(await h.reconcileMessage(journal,'send:A','A'),false);
  assert.equal(finished.length,0);
  receipt={accepted:true,messages:[{role:'user',id:'u'},{role:'assistant',id:'r'}]};
  assert.equal(await h.reconcileMessage(journal,'send:A','A'),true);
  assert.deepEqual(finished,[['send:A','stable']]);
  assert.equal(applied.length,1);
  assert.ok(calls.every(path=>path.startsWith('/operation-receipt?')&&path.includes('conversation_id=A')));
});

test('receipt recovery does not erase identical text with a changed model or mode',async()=>{
  const finished=[];
  const h={URLSearchParams,journal:{read:()=>({key:'stable'})},
    state:{activeConversationId:'A',composerEpoch:1,messages:[],pendingAttachments:[],quote:null},
    el:{chatTitle:{textContent:''},composerInput:{value:'same text'}},
    apiFetch:async(path)=>path.includes('operation-receipt') ?
      {accepted:true,request_id:'r',assistant_message_id:'m',user_message_id:'u'} :
      {conversation:{title:'A'},messages:[{id:'u',role:'user',content:'same text'},
        {id:'m',role:'assistant',request_id:'r',status:'completed'}]},
    renderMessages(){},showToast(){},
    localStorage:{removeItem(){throw Error('draft must survive');}},
    finishWrite:async(...args)=>finished.push(args),autoResizeTextarea(){throw Error('draft changed');}
  };
  vm.createContext(h);
  vm.runInContext(extract(chat,'resolvePendingWrite',true),h);
  await h.resolvePendingWrite('send:A','A');
  assert.equal(h.el.composerInput.value,'same text');
  assert.deepEqual(finished,[['send:A','stable']]);
});

test('Create refuses binding to a different account after login changes',async()=>{
  const h={state:{storage_scope:'account-A'},read:async()=>({conversation_id:'B',storage_scope:'account-B'})};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'messageScope',true),h);
  await assert.rejects(h.messageScope(),{code:'conversation_changed'});
  assert.equal(h.state.conversation_id,undefined);
});
test('receipt from an older topic releases marker without rendering its messages',async()=>{
  const calls=[],finished=[],applied=[];
  const h={URLSearchParams,state:{conversation_id:'B'},
    read:async path=>{calls.push(path);return {accepted:true,messages:[{role:'assistant',id:'old'}]};},
    applyResult:data=>applied.push(data),notify(){}};
  const journal={read:()=>({key:'stable',context:'A'}),finish:async(...args)=>finished.push(args)};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'reconcileMessage',true),h);
  assert.equal(await h.reconcileMessage(journal,'send','B'),true);
  assert.match(calls[0],/conversation_id=A/);
  assert.equal(applied.length,0);
  assert.deepEqual(finished,[['send','stable']]);
});


function recoveryHarness() {
  const calls=[],notices=[];
  let pending={key:'paid-key',context:'A'}, accepted=false, confirm=false;
  const journal={read:scope=>{assert.equal(scope,'send');return pending;},
    finish:async(scope,key)=>{assert.equal(scope,'send');assert.equal(key,pending.key);pending=null;}};
  const h={state:{conversation_id:'A'},URLSearchParams,window:{confirm:()=>confirm},
    notify:s=>notices.push(s),reconcileMessage:async(j,scope,topic)=>{
      calls.push(['receipt',j===journal,scope,topic]);
      if(accepted) pending=null;
      return accepted;
    },
    post:async(path,body,timeout)=>{calls.push(['post',path,timeout]);return {released:true,conversation_id:'A'};}};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'canStartNewTopic',true),h);
  return {h,journal,calls,notices,confirm:()=>{confirm=true;},accept:()=>{accepted=true;},marker:()=>pending};
}
test('starting a new topic requires reconciliation and explicit consent',async()=>{
  const {h,journal,calls,accept,marker}=recoveryHarness();
  assert.equal(await h.canStartNewTopic(journal,'A'),false);
  assert.equal(marker().key,'paid-key');
  assert.equal(calls.length,1);
  accept();
  assert.equal(await h.canStartNewTopic(journal,'A'),false,'leave recovered response visible');
  assert.equal(marker(),null);
  assert.equal(await h.canStartNewTopic(journal,'A'),true);
  assert.equal(calls.length,2);
});
test('only a matching committed fence releases an unaccepted operation',async()=>{
  const {h,journal,calls,confirm,marker}=recoveryHarness();
  confirm();
  assert.equal(await h.canStartNewTopic(journal,'A'),true);
  assert.equal(marker(),null);
  assert.match(calls[1][1],/^\/operation-release\?conversation_id=A&client_key=paid-key$/);
  assert.equal(calls[1][2],55000);
});
test('an accepted or mismatched release reply cannot clear the marker',async()=>{
  for(const reply of [{released:false,reason:'accepted'},{released:true,conversation_id:'B'},{}]){
    const {h,journal,confirm,marker}=recoveryHarness();
    confirm();h.post=async()=>reply;
    assert.equal(await h.canStartNewTopic(journal,'A'),false);
    assert.equal(marker().key,'paid-key');
  }
});
test('lost release reply and failed receipt lookup preserve the original key',async()=>{
  const {h,journal,confirm,marker}=recoveryHarness();
  confirm();
  h.post=async()=>{throw Error('offline');};
  await assert.rejects(h.canStartNewTopic(journal,'A'),/offline/);
  assert.equal(marker().key,'paid-key');
  h.reconcileMessage=async()=>{throw Error('receipt unavailable');};
  await assert.rejects(h.canStartNewTopic(journal,'A'),/receipt unavailable/);
  assert.equal(marker().key,'paid-key');
});
test('changed active conversation prevents release after a delayed lookup',async()=>{
  const {h,journal,confirm,marker}=recoveryHarness();
  confirm();h.reconcileMessage=async()=>{h.state.conversation_id='B';return false;};
  h.post=()=>{throw Error('unexpected write');};
  assert.equal(await h.canStartNewTopic(journal,'A'),false);
  assert.equal(marker().key,'paid-key');
});

test('new topic handler does not use a successful topic creation as a payment receipt',()=>{
  const start=dispatch.indexOf("newButton.addEventListener('click'");
  assert.notEqual(start,-1);
  const end=dispatch.indexOf('  var voiceUrl',start);
  assert.notEqual(end,-1);
  const handler=dispatch.slice(start,end);
  assert.ok(handler.indexOf('await canStartNewTopic')>=0);
  assert.ok(handler.indexOf('await canStartNewTopic')<handler.indexOf("post('/new'"));
  assert.doesNotMatch(handler,/journal\.finish\(/);
});


test('paid confirmation recovery reads only and distinguishes saved decision from result',async()=>{
  const calls=[],applied=[],notices=[];
  let receipt={confirmation_id:'card-1',conversation_id:'A',decision:'confirmed',
    result_saved:false,messages:[{id:'card'}]};
  const h={URLSearchParams,api:'/studio/products/p/dispatch',state:{conversation_id:'A'},
    feed:{querySelectorAll:()=>[]},
    read:async path=>{calls.push(path);return receipt;},
    applyResult:data=>applied.push(data),notify:s=>notices.push(s)};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'recoverConfirmation',true),h);
  assert.equal(await h.recoverConfirmation({confirmation_id:'card-1'},'A'),'confirmed');
  assert.match(calls[0],/^\/confirmation-receipt\?confirmation_id=card-1$/);
  assert.equal(applied.length,1);
  assert.match(notices[0],/результат пока не сохранён/);
  receipt={...receipt,result_saved:true,messages:[{id:'card'},{id:'exact-reply'}]};
  await h.recoverConfirmation({confirmation_id:'card-1'},'A');
  assert.equal(applied[1].messages[1].id,'exact-reply');
  assert.equal(notices.length,1);
});

test('confirmation recovery never applies a receipt to another topic or card',async()=>{
  const h={URLSearchParams,state:{conversation_id:'B'},
    read:async()=>({confirmation_id:'card-1',conversation_id:'A',decision:'confirmed',
      result_saved:true,messages:[{id:'old'}]}),
    applyResult(){throw Error('unexpected render');},notify(){}};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'recoverConfirmation',true),h);
  await assert.rejects(h.recoverConfirmation({confirmation_id:'card-1'},'A'),/текущей теме/);
  h.state.conversation_id='A';
  await assert.rejects(h.recoverConfirmation({confirmation_id:'card-2'},'A'),/текущей теме/);
});


test('confirmation recovery displays only a verified linked video task',async()=>{
  const base='/studio/products/p', id='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
  const rendered=[],appended=[],notices=[];
  const receipt={confirmation_id:'card-1',conversation_id:'A',decision:'confirmed',
    result_saved:false,messages:[{id:'card'}],
    task_receipt:{task_id:id,status:'running',href:base+'/whiteboard/'+id}};
  const h={URLSearchParams,api:base+'/dispatch',state:{conversation_id:'A'},
    read:async()=>receipt,applyResult(){},notify:s=>notices.push(s),
    renderTask:task=>{
      rendered.push(task);
      const node={dataset:{},remove(){appended.splice(appended.indexOf(node),1);}};
      return node;
    },
    feed:{appendChild:node=>appended.push(node),querySelectorAll:()=>[...appended]},
    syncConversationLayout(){},toBottom(){}};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'recoverConfirmation',true),h);
  await h.recoverConfirmation({confirmation_id:'card-1'},'A');
  assert.equal(rendered[0].task_id,id);
  assert.equal(rendered[0].status,'running');
  assert.equal(appended.length,1);
  await h.recoverConfirmation({confirmation_id:'card-1'},'A');
  assert.equal(appended.length,1,'repeated checks replace rather than duplicate the card');
  receipt.task_receipt.href='/studio/products/other/whiteboard/'+id;
  await h.recoverConfirmation({confirmation_id:'card-1'},'A');
  assert.equal(appended.length,0);
  assert.match(notices.at(-1),/результат пока не сохранён/);
});


test('content cards use receipt recovery even when not labelled paid',()=>{
  const h={};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'recoverableConfirmation'),h);
  for(const format of ['post','package','story','static_image','short_video']){
    assert.equal(h.recoverableConfirmation({paid:false,editable:{format}}),true);
  }
  assert.equal(h.recoverableConfirmation({paid:true}),true);
  assert.equal(h.recoverableConfirmation({paid:false}),false);
});

test('confirmation recovery links the exact content task without another write',async()=>{
  const base='/studio/products/p', id='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
  const rendered=[],appended=[];
  const h={URLSearchParams,api:base+'/dispatch',state:{conversation_id:'A'},
    read:async()=>({confirmation_id:'card-1',conversation_id:'A',decision:'confirmed',
      result_saved:false,messages:[{id:'card'}],
      task_receipt:{task_id:id,status:'completed',href:base+'/tasks/'+id}}),
    post(){throw Error('unexpected write');},applyResult(){},notify(){},
    renderTask:task=>{rendered.push(task);return {dataset:{}};},
    feed:{appendChild:node=>appended.push(node),querySelectorAll:()=>[]},
    syncConversationLayout(){},toBottom(){}};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'recoverConfirmation',true),h);
  assert.equal(await h.recoverConfirmation({confirmation_id:'card-1'},'A'),'confirmed');
  assert.equal(rendered[0].href,base+'/tasks/'+id);
  assert.equal(rendered[0].status,'completed');
  assert.equal(appended.length,1);
});


function confirmationAnswerHarness() {
  const request=deferred(), reads=[],applied=[],events=[],notices=[];
  const h={state:{conversation_id:'A'},busy:false,
    setBusy(v){h.busy=v;},
    root:{classList:{contains:()=>true},dispatchEvent:e=>events.push(e)},
    CustomEvent:class {constructor(type,opts){this.type=type;this.detail=opts.detail;}},
    input:{value:''},grow(){},
    post(path){assert.equal(path,'/confirm');return request.promise;},
    recoverConfirmation:async(block,topic)=>{reads.push([block.confirmation_id,topic]);return 'declined';},
    applyResult:data=>applied.push(data),notify:m=>notices.push(m)};
  vm.createContext(h);
  vm.runInContext(extract(dispatch,'recoverableConfirmation')+'\n'+extract(dispatch,'answer'),h);
  return {h,request,reads,applied,events,notices};
}

test('replayed paid confirmation reads saved decision and never announces a new approval',async()=>{
  const {h,request,reads,applied,events}=confirmationAnswerHarness();
  const waiting=h.answer({confirmation_id:'card-1',paid:true},true,{},{});
  request.resolve({replayed:true,messages:[{id:'card',state:'declined'}]});
  await waiting;
  assert.deepEqual(reads,[['card-1','A']]);
  assert.equal(applied.length,0);
  assert.equal(events.length,0);
  assert.equal(h.busy,false);
});

test('confirmation response from the former topic cannot replace the new topic',async()=>{
  const {h,request,reads,applied,events}=confirmationAnswerHarness();
  const waiting=h.answer({confirmation_id:'card-1',paid:true},true,{},{});
  h.state.conversation_id='B';
  request.resolve({messages:[{id:'reply'}]});
  await waiting;
  assert.equal(applied.length,0);
  assert.equal(events.length,0);
  assert.equal(reads.length,0);
  assert.equal(h.busy,false);
});

test('ordinary confirmation retains explicit success event; replay never fabricates it',async()=>{
  const first=confirmationAnswerHarness();
  const waiting=first.h.answer({confirmation_id:'card-1',paid:true},true,{},{});
  first.request.resolve({messages:[{id:'reply'}]});
  await waiting;
  assert.equal(first.applied.length,1);
  assert.equal(first.events[0].detail.confirmed,true);
  const second=confirmationAnswerHarness();
  const replay=second.h.answer({confirmation_id:'card-2',paid:false},true,{},{});
  second.request.resolve({replayed:true,messages:[{id:'saved'}]});
  await replay;
  assert.equal(second.applied.length,1);
  assert.equal(second.events.length,0);
});
