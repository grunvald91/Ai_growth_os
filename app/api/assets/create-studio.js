/* Create is a second entry to the existing dispatcher, not a second STT implementation. */
(function(){
  'use strict';
  const screen=document.querySelector('.sg-create-screen');
  if(!screen)return;
  const root=screen.querySelector('.sg-create-dispatch');
  const composer=document.getElementById('dp-input');
  const platform=document.getElementById('sg-create-platform');
  const count=document.getElementById('sg-create-count');
  const platformRow=document.getElementById('sg-create-platform-row');
  const countRow=document.getElementById('sg-create-count-row');
  const modelRow=document.getElementById('sg-create-model-row');
  const vkRatioRow=document.getElementById('sg-create-vk-ratio-row');
  const vkReviewTip=document.getElementById('sg-create-vk-review-tip');
  const vkImageRadios=screen.querySelectorAll('[name="vk_image_enabled"]');
  const vkModelChoice=document.getElementById('sg-create-vk-model-choice');
  const vkModelChoiceRow=document.getElementById('sg-create-vk-model-choice-row');
  const summary=document.getElementById('sg-create-review-summary');
  const formatOptions=document.getElementById('sg-create-format-options');
  const videoSettings=document.getElementById('sg-create-video-settings');
  const advanced=document.getElementById('sg-create-advanced');
  const videoAdvanced=document.getElementById('sg-create-video-advanced');
  const aspectRow=document.getElementById('sg-create-aspect-row');
  const storyRatio=document.getElementById('sg-create-story-ratio');
  // The server already rendered every field in its final location.
  const aspect=document.getElementById('sg-create-aspect');
  const channels={
    post:[['telegram','Telegram'],['vk','ВКонтакте'],['dzen','Дзен'],['vc_ru','vc.ru'],['tenchat','TenChat']],
    story:[['telegram','Telegram Stories'],['vk','Истории ВК'],['instagram_reels','Instagram Stories']],
    short_video:[['youtube_shorts','YouTube Shorts'],['instagram_reels','Instagram Reels'],['vk_clips','VK Клипы']],
    static_image:[['telegram','Telegram'],['vk','ВКонтакте'],['dzen','Дзен'],['vc_ru','vc.ru'],['tenchat','TenChat'],['instagram_reels','Instagram']],
    package:[]
  };
  const defaults={post:'telegram',story:'telegram',short_video:'youtube_shorts',
    static_image:'telegram',package:''};
  const panel=document.getElementById('sg-create-info-panel');
  const topics=document.getElementById('sg-create-suggestions');
  let topicRequest=null;
  function cancelTopicRequest(){
    if(topicRequest)topicRequest.abort();
    topicRequest=null;
  }
  const base=root.getAttribute('data-api').replace(/\/dispatch$/, '');
  const platformStatus=document.getElementById('sg-create-platform-status');
  let savedConnections=null;
  function refreshPlatformStatus(){
    if(!platformStatus)return;
    const state=savedConnections && savedConnections[platform.value] &&
      savedConnections[platform.value].state;
    platformStatus.textContent=state==='configured'
      ? 'Подключение сохранено · доступ проверим при публикации.'
      : state==='not_configured'
        ? 'Публикация не подключена · черновик доступен.'
        : 'Статус публикации неизвестен · черновик доступен.';
  }
  Promise.resolve().then(()=>window.ServGoNetwork.readJson(base+'/create/platforms.json',{
    headers:{Accept:'application/json'}}))
    .then(data=>{savedConnections=data;refreshPlatformStatus();})
    .catch(()=>refreshPlatformStatus());

  let infoTrigger=null;
  function dismissInfo(restoreFocus=false){
    panel.hidden=true;
    if(infoTrigger){
      infoTrigger.setAttribute('aria-expanded','false');
      if(restoreFocus)infoTrigger.focus();
      infoTrigger=null;
    }
  }
  function info(title,detail,trigger){
    if(!panel.hidden && infoTrigger===trigger){dismissInfo(true);return;}
    dismissInfo();
    infoTrigger=trigger;
    trigger.setAttribute('aria-expanded','true');
    const anchor=trigger.closest('.sg-create-tool,.sg-create-intro');
    if(anchor)anchor.after(panel);
    panel.replaceChildren();
    const row=document.createElement('div');row.className='sg-create-info-heading';
    const heading=document.createElement('strong');heading.textContent=title;
    const close=document.createElement('button');close.type='button';close.textContent='×';
    close.setAttribute('aria-label','Закрыть описание');close.onclick=()=>dismissInfo(true);
    row.append(heading,close);
    const text=document.createElement('p');text.textContent=detail;
    panel.append(row,text);panel.hidden=false;
    panel.scrollIntoView({block:'nearest',inline:'nearest',behavior:'auto'});
  }
  screen.querySelectorAll('[data-sg-info]').forEach(button=>{
    button.addEventListener('click',()=>info(button.dataset.sgInfo,button.dataset.sgDescription,button));
  });
  screen.querySelector('[data-sg-about]').addEventListener('click',event=>{
    info('Как работает ИИ-команда',
      'Мы используем подтверждённый профиль вашей компании и доступные исследования аудитории, '+
      'затем стратег формирует подход, специалисты готовят материал, а проверка ищет проблемы качества. '+
      'Готовый результат появляется в заданиях для вашего просмотра. Публикация — отдельное действие.',event.currentTarget);
  });
  function imageEnabled(){
    const checked=screen.querySelector('[name="vk_image_enabled"]:checked');
    return !checked || checked.value==='yes';
  }
  function updateSummary(){
    if(!summary)return;
    const names={post:'Пост',story:'Stories',static_image:'Изображение',
      short_video:'Видеосценарий',whiteboard:'Простое видео MP4',motion_lite:'Анимационное видео MP4',package:'Контент-пакет'};
    const key=root.getAttribute('data-create-format');
    const platformLabel=platform.selectedOptions && platform.selectedOptions[0]
      ? platform.selectedOptions[0].textContent : '';
    let line=names[key]||'Материал';
    if(platformLabel && (key!=='whiteboard'&&key!=='motion_lite') && key!=='package')line+=' · '+platformLabel;
    if(key==='post' && platform.value==='vk'){
      line+=imageEnabled()?' · с иллюстрацией':' · только текст';
    }
    if(key==='story')line+=count.value?' · '+count.value+' экранов':' · число экранов автоматически';
    if(key==='static_image' && aspect.value)line+=' · '+aspect.value;
    if(key==='whiteboard'||key==='motion_lite'){
      const length=document.getElementById('sg-create-video-length').value;
      line+=' · '+(length==='auto'?'Авто':length+' с');
    }
    summary.textContent=line;
  }
  let lastVkModel='auto';
  function syncVkImage(){
    const show=root.getAttribute('data-create-format')==='post' && platform.value==='vk';
    const withImage=show && imageEnabled();
    // One control owns both the UI selection and the dispatcher payload.
    // Preserve the chosen model across image/text toggles.
    if(vkModelChoice){
      if(withImage){
        if(vkModelChoice.value==='none')vkModelChoice.value=lastVkModel;
      }else if(vkModelChoice.value!=='none'){
        lastVkModel=vkModelChoice.value;
        vkModelChoice.value='none';
      }
    }
    const vkImageShell=document.getElementById('sg-create-vk-image-primary');
    if(vkImageShell)vkImageShell.hidden=!show;
    if(vkModelChoiceRow)vkModelChoiceRow.hidden=!withImage;
    if(vkRatioRow)vkRatioRow.hidden=!withImage;
    if(vkReviewTip)vkReviewTip.hidden=!withImage;
    updateFormatOptionVisibility();
    updateSummary();
  }
  function updateFormatOptionVisibility(){
    const key=root.getAttribute('data-create-format');
    const show=(key==='whiteboard'||key==='motion_lite') || key==='story' || key==='static_image' ||
      (key==='post' && platform.value==='vk' && imageEnabled());
    if(formatOptions)formatOptions.hidden=!show;
  }
  vkImageRadios.forEach(radio=>radio.addEventListener('change',syncVkImage));
  if(vkModelChoice)vkModelChoice.addEventListener('change',syncVkImage);
  if(count)count.addEventListener('change',updateSummary);
  if(aspect)aspect.addEventListener('change',updateSummary);
  platform.addEventListener('change',()=>{syncVkImage();refreshPlatformStatus();});

  const allFormats=screen.querySelector('#sg-create-all-formats');
  const formatButtons=Array.from(screen.querySelectorAll('[data-sg-format]'));
  function updateFormatDensity(key,expanded=false){
    const video=key==='whiteboard'||key==='motion_lite';
    screen.dataset.videoMode=String(video);
    screen.dataset.formatsExpanded=String(video&&expanded);
    allFormats.hidden=!video;
    allFormats.setAttribute('aria-expanded',String(video&&expanded));
    const formatsLabel=video&&expanded?'Свернуть форматы':'Все форматы';
    allFormats.querySelector('.sg-create-all-formats-label').textContent=formatsLabel;
    allFormats.setAttribute('aria-label',formatsLabel);
    allFormats.title=formatsLabel;
    formatButtons.forEach(button=>{
      const format=button.dataset.sgFormat;
      button.hidden=video&&!expanded&&format!=='whiteboard'&&format!=='motion_lite';
    });
  }
  allFormats.addEventListener('click',()=>{
    updateFormatDensity(root.getAttribute('data-create-format'),allFormats.getAttribute('aria-expanded')!=='true');
  });
  function chooseFormat(key){
    const selected=screen.querySelector('[data-sg-format="'+key+'"]');
    if(!selected)return;
    if(root.getAttribute('data-create-format')!==key){
      // Invalidate suggestions from the previous material format immediately.
      cancelTopicRequest();
      topics.hidden=true;
      topics.replaceChildren();
    }
    const previousFormat=root.getAttribute('data-create-format');
    root.setAttribute('data-create-format',key);
    updateFormatDensity(key);
    if(previousFormat!==key){
      restoreVideoPreferences(key);
      if(key==='whiteboard'||key==='motion_lite'){
        closeVideoSheet(false);
      }
    }
    preferences.lastFormat=key;
    storePreferences();
    screen.querySelectorAll('[data-sg-format]').forEach(button=>{
      button.setAttribute('aria-pressed',button===selected?'true':'false');
    });
    platformRow.hidden=!channels[key] || channels[key].length===0;
    const platformShell=document.getElementById('sg-create-primary-platform');
    if(platformShell)platformShell.hidden=platformRow.hidden;
    if(videoSettings)videoSettings.hidden=(key!=='whiteboard'&&key!=='motion_lite');
    countRow.hidden=key!=='story';
    modelRow.hidden=key!=='story' && key!=='static_image';
    aspectRow.hidden=key!=='static_image';
    storyRatio.hidden=key!=='story';
    if(key!=='static_image') aspect.value='';
    const previous=platform.value;
    platform.replaceChildren();
    (channels[key]||[]).forEach(([value,label])=>{
      const option=document.createElement('option');option.value=value;option.textContent=label;
      platform.append(option);
    });
    if(channels[key] && channels[key].some(([value])=>value===previous)) platform.value=previous;
    else platform.value=defaults[key]||'';
    syncVkImage();
    refreshPlatformStatus();
    const names={post:'Пост',story:'Stories',static_image:'Изображение',
      short_video:'Видеосценарий',whiteboard:'Простое видео',motion_lite:'Анимационное видео',package:'Полный пакет'};
    const context=document.getElementById('sg-create-context');
    const formatHelp=document.getElementById('sg-create-format-help');
    if(formatHelp)formatHelp.textContent=selected.dataset.sgDescription || '';
    context.textContent='';
    const action=document.getElementById('dp-send');
    const actionLabel=key==='whiteboard'||key==='motion_lite'?'Создать видео':'Проверить задание';
    action.firstChild.textContent=actionLabel+' ';
    action.setAttribute('aria-label',actionLabel);
    composer.setAttribute('enterkeyhint',key==='whiteboard'||key==='motion_lite'?'enter':'send');
    const voiceLabel=document.getElementById('dp-voice-overlay-text');
    if(voiceLabel)voiceLabel.textContent=key==='whiteboard'||key==='motion_lite'
      ?'Отпустите, чтобы добавить тему':'Отпустите, чтобы отправить';
    if(advanced) advanced.hidden=(key==='whiteboard'||key==='motion_lite');
    if(videoAdvanced) videoAdvanced.hidden=(key!=='whiteboard'&&key!=='motion_lite');
    if(key!=='whiteboard'&&key!=='motion_lite')closeVideoSheet(false);
    const examples={post:'Например: зачем бизнесу CRM?',story:'Например: 5 советов для клиентов',
      static_image:'Например: баннер о новой услуге',short_video:'Например: знакомство с продуктом',
      whiteboard:'О чём будет видео?',motion_lite:'О чём будет видео?',package:'Например: запуск новой услуги'};
    composer.dataset.createTopicPlaceholder=examples[key] || examples.post;
    composer.placeholder=composer.dataset.createTopicPlaceholder;

  }
  screen.querySelectorAll('[data-sg-format]').forEach(button=>{
    button.addEventListener('click',()=>chooseFormat(button.dataset.sgFormat));
  });
  // The default post is already fully rendered on the server.
  syncVkImage();
  screen.querySelector('[data-sg-suggest]').addEventListener('click',async()=>{
    cancelTopicRequest();
    const controller=new AbortController();
    topicRequest=controller;
    const requestedFormat=root.getAttribute('data-create-format') || 'post';
    topics.hidden=false;topics.replaceChildren();
    const status=document.createElement('p');status.textContent='Подбираем темы из профиля компании…';topics.append(status);
    try{
      const data=await window.ServGoNetwork.readJson(base+'/create/topics.json?format='+encodeURIComponent(requestedFormat),
        {headers:{Accept:'application/json'},signal:controller.signal});
      // An older response must never overwrite a newer request or another format.
      if(controller.signal.aborted || topicRequest!==controller ||
        root.getAttribute('data-create-format')!==requestedFormat)return;
      topics.replaceChildren();
      const list=Array.isArray(data.topics)?data.topics:[];
      if(!list.length){
        const note=document.createElement('p');note.textContent=data.message||'В профиле пока нет данных для предложений.';
        topics.append(note);
        const link=document.createElement('a');link.href=base+'/profile';link.textContent='Дополнить профиль компании';
        topics.append(link);return;
      }
      const title=document.createElement('strong');title.textContent='Выберите тему';topics.append(title);
      list.forEach(item=>{
        if(typeof item.topic!=='string')return;
        const button=document.createElement('button');button.type='button';button.textContent=item.topic;
        button.addEventListener('click',()=>{
          composer.value=item.topic;
          composer.dispatchEvent(new Event('input',{bubbles:true}));
          topics.hidden=true;composer.focus();
        });
        topics.append(button);
      });
    }catch(error){
      if(!controller.signal.aborted && topicRequest===controller &&
          root.getAttribute('data-create-format')===requestedFormat)
        status.textContent='Не удалось получить предложения. Вы можете задать тему самостоятельно.';
    }finally{
      if(topicRequest===controller)topicRequest=null;
    }
  });

  // Inline assistance panels are dismissible as well. Ignore their own
  // launcher buttons so a tap on an info icon can switch descriptions.
  document.addEventListener('pointerdown',event=>{
    if(!(event.target instanceof Element))return;
    if(!panel.hidden && !panel.contains(event.target) &&
       !event.target.closest('[data-sg-info],[data-sg-about]'))dismissInfo();
    if(!topics.hidden && !topics.contains(event.target) &&
       !event.target.closest('[data-sg-suggest]')){
      topics.hidden=true;
      cancelTopicRequest();
    }
  });

  // Quick settings stay visible. The modal sheet owns only advanced fields.
  const grip=document.getElementById('sg-create-video-grip');
  const sheet=document.getElementById('sg-create-video-sheet');
  const sheetTrigger=document.getElementById('sg-create-sheet-trigger');
  const sheetClose=document.getElementById('sg-create-sheet-close');
  const sheetDone=document.getElementById('sg-create-sheet-done');
  const scriptTrigger=document.getElementById('sg-create-script-trigger');
  const scriptEditor=document.getElementById('sg-create-script-editor');
  const scriptField=document.getElementById('sg-create-video-script');
  const scriptCount=document.getElementById('sg-create-script-count');
  const scriptStatus=document.getElementById('sg-create-script-status');
  const settingsFields=sheet.querySelector('.sg-create-video-advanced-fields');
  const sheetTitle=document.getElementById('sg-create-sheet-title');
  const logoTrigger=document.getElementById('sg-create-logo-trigger');
  const logoEditor=document.getElementById('sg-create-logo-editor');
  const logoPosition=document.getElementById('sg-create-video-logo-position');
  const logoPreview=document.getElementById('sg-create-logo-preview');
  const logoAvailability=document.getElementById('sg-create-logo-availability');
  document.getElementById('sg-create-brand-link').href=base+'/brand-kit';
  function syncLogo(){
    document.getElementById('sg-create-logo-status').textContent=({off:'Выкл.',start:'Начало',end:'Конец',throughout:'Весь ролик',end_card:'Заставка'})[logoPosition.value];
  }
  let logoRequest=null;
  function cancelLogoRequest(){
    if(logoRequest)logoRequest.abort();
    logoRequest=null;
    logoPreview.onload=null;
    logoPreview.onerror=null;
  }
  async function loadLogo(){
    cancelLogoRequest();
    const controller=new AbortController();
    logoRequest=controller;
    const current=()=>logoRequest===controller && !controller.signal.aborted;
    logoPreview.hidden=true;
    logoPreview.removeAttribute('src');
    logoAvailability.textContent='Проверяю фирменный стиль…';
    try{
      const data=await window.ServGoNetwork.readJson(base+'/brand-kit/state',{signal:controller.signal});
      if(!current())return;
      const active=data.versions.find(version=>version.id===data.active_version_id&&version.status==='approved');
      const id=active?.config?.logos?.original;
      if(typeof id!=='string'||!/^[0-9a-f-]{36}$/i.test(id)){
        logoAvailability.textContent='Нет утверждённого логотипа';
        return;
      }
      logoPreview.onload=()=>{if(current()){logoPreview.hidden=false;logoAvailability.textContent='Логотип компании';}};
      logoPreview.onerror=()=>{if(current()){logoPreview.hidden=true;logoAvailability.textContent='Логотип недоступен';}};
      logoPreview.src=base+'/brand-kit/assets/'+encodeURIComponent(id);
    }catch(_){if(current())logoAvailability.textContent='Не удалось загрузить фирменный стиль';}
  }
  const ctaTrigger=document.getElementById('sg-create-cta-trigger');
  const ctaEditor=document.getElementById('sg-create-cta-editor');
  const ctaPosition=document.getElementById('sg-create-video-cta-position');
  const ctaField=document.getElementById('sg-create-video-cta');
  const ctaButtons=ctaEditor.querySelectorAll('[data-cta-position]');
  function syncCTA(){
    const pos=ctaPosition.value;
    ctaButtons.forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.ctaPosition===pos)));
    document.getElementById('sg-create-cta-status').textContent=({'start':'В начале','middle':'В середине','end':'В конце','off':'Выкл.'})[pos];
    document.getElementById('sg-create-cta-text-row').hidden=pos==='off';
  }
  ctaButtons.forEach(button=>button.addEventListener('click',()=>{
    ctaPosition.value=button.dataset.ctaPosition;
    ctaPosition.dispatchEvent(new Event('change',{bubbles:true}));
  }));
  let activeSheetTrigger=sheetTrigger;
  function syncScript(){
    const count=scriptField.value.length;
    scriptCount.textContent=count+' / 12000';
    scriptStatus.textContent=scriptField.value.trim()?'Добавлен':'Добавить';
  }
  scriptField.addEventListener('input',syncScript);
  document.getElementById('sg-create-script-clear').addEventListener('click',()=>{
    scriptField.value='';syncScript();scriptField.focus();
  });
  syncScript();
  const videoLength=document.getElementById('sg-create-video-length');
  // Keep the dispatcher field as the sole payload value. The segmented
  // control is progressive enhancement; without JS the native select remains.
  const lengthSwitch=document.getElementById('sg-create-duration-switch');
  const lengthButtons=lengthSwitch.querySelectorAll('[data-video-length]');
  function syncLength(){
    lengthButtons.forEach(button=>button.setAttribute('aria-pressed',
      String(button.dataset.videoLength===videoLength.value)));
  }
  lengthButtons.forEach(button=>button.addEventListener('click',()=>{
    videoLength.value=button.dataset.videoLength;
    videoLength.dispatchEvent(new Event('change',{bubbles:true}));
  }));
  document.getElementById('sg-create-video-length-fallback').hidden=true;
  lengthSwitch.hidden=false;

  // Browser-local preferences, scoped to the current product. Do not retain
  // topic, script, source material or background notes as reusable defaults.
  const preferenceKey='sg-create-preferences-v1:'+base;
  const preferenceFields=['length','image','profile','review','science','budget','cta-position','cta','logo-position'];
  function clearVideoDraft(){
    // These describe a single video, not the reusable company preferences.
    ['script','notes','references'].forEach(id=>{
      document.getElementById('sg-create-video-'+id).value='';
    });
    syncScript();
  }
  root.addEventListener('sg:create:new-topic',clearVideoDraft);
  root.addEventListener('sg:create:video-submitted',event=>{
    // A user may already be editing a new draft while the network returns.
    const submitted=event.detail||{};
    for(const [id,key] of [['script','source_script'],['notes','background_notes'],['references','reference_materials']]){
      const field=document.getElementById('sg-create-video-'+id);
      if(field.value.trim()===submitted[key])field.value='';
    }
    syncScript();
  });
  const videoField=id=>document.getElementById('sg-create-video-'+id);
  const isVideo=key=>key==='whiteboard'||key==='motion_lite';
  function currentValue(field){return field.type==='checkbox'?field.checked:field.value;}
  const defaultVideo=Object.fromEntries(preferenceFields.map(id=>[id,currentValue(videoField(id))]));
  let preferences={lastFormat:'post',video:{}};
  try{
    const saved=JSON.parse(localStorage.getItem(preferenceKey)||'null');
    if(saved && typeof saved==='object' && typeof saved.lastFormat==='string' &&
       saved.video && typeof saved.video==='object'){
      preferences={lastFormat:saved.lastFormat,video:Object.fromEntries(
        ['whiteboard','motion_lite'].filter(key=>saved.video[key] &&
          typeof saved.video[key]==='object').map(key=>[key,saved.video[key]]))};
    }
  }catch(_){/* storage unavailable or invalid */}
  function storePreferences(){
    try{localStorage.setItem(preferenceKey,JSON.stringify(preferences));}catch(_){}
  }
  function saveVideoPreferences(){
    const key=root.getAttribute('data-create-format');
    if(!isVideo(key))return;
    preferences.video[key]=Object.fromEntries(preferenceFields.map(id=>[id,currentValue(videoField(id))]));
    storePreferences();
  }
  function restoreVideoPreferences(key){
    if(!isVideo(key))return;
    const saved=preferences.video[key]||{};
    preferenceFields.forEach(id=>{
      const field=videoField(id);
      const value=saved[id];
      if(field.type==='checkbox')field.checked=typeof value==='boolean'?value:defaultVideo[id];
      else if(field.tagName==='TEXTAREA')field.value=typeof value==='string'?value.slice(0,200):defaultVideo[id];
      else field.value=Array.from(field.options).some(option=>option.value===value)?value:defaultVideo[id];
    });
    syncLength();syncCTA();syncLogo();
  }
  preferenceFields.forEach(id=>videoField(id).addEventListener('change',()=>{
    syncLength();syncCTA();syncLogo();updateSummary();saveVideoPreferences();
  }));
  syncLength();syncCTA();syncLogo();
  ctaField.addEventListener('input',saveVideoPreferences);
  // Native modal top layer avoids transformed/overflowing PWA ancestors.
  // Height is anchored to the bottom; the entire sheet follows the handle.
  let gesture=null, suppressClickUntil=0, closingAnimation=null;
  const reducedMotion=()=>window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  function setSnap(snap){
    sheet.dataset.snap=snap;
    grip.setAttribute('aria-expanded',String(snap==='full'));
    grip.setAttribute('aria-label',snap==='full'?'Свернуть настройки':'Развернуть настройки');
    sheet.style.removeProperty('height');
  }
  function stopClosing(){
    if(closingAnimation){closingAnimation.cancel();closingAnimation=null;}
  }
  function openVideoSheet(mode='settings'){
    if(videoAdvanced.hidden)return;
    if(sheet.open){stopClosing();return;}
    const scriptMode=mode==='script',ctaMode=mode==='cta',logoMode=mode==='logo';
    activeSheetTrigger=scriptMode?scriptTrigger:ctaMode?ctaTrigger:logoMode?logoTrigger:sheetTrigger;
    sheet.dataset.mode=mode;
    settingsFields.hidden=mode!=='settings';
    scriptEditor.hidden=!scriptMode;
    ctaEditor.hidden=!ctaMode;
    logoEditor.hidden=!logoMode;
    sheetTitle.textContent=scriptMode?'Свой сценарий':ctaMode?'Призыв к действию':logoMode?'Логотип':'Настройки видео';
    sheetClose.setAttribute('aria-label',scriptMode?'Закрыть сценарий':ctaMode?'Закрыть призыв':logoMode?'Закрыть логотип':'Закрыть настройки');
    if(logoMode)loadLogo();
    setSnap(scriptMode?'full':'compact');
    syncScript();syncCTA();
    sheet.showModal();
    activeSheetTrigger.setAttribute('aria-expanded','true');
    sheetClose.focus({preventScroll:true});
  }
  function finishSheetClose(){
    cancelLogoRequest();
    stopClosing();
    gesture=null;
    sheet.classList.remove('is-dragging');
    sheet.style.removeProperty('height');
    if(sheet.open)sheet.close();
    sheetTrigger.setAttribute('aria-expanded','false');
    scriptTrigger.setAttribute('aria-expanded','false');
    ctaTrigger.setAttribute('aria-expanded','false');
    logoTrigger.setAttribute('aria-expanded','false');
    syncScript();syncCTA();syncLogo();
  }
  function closeVideoSheet(animate=true){
    if(!sheet.open)return;
    if(!animate||reducedMotion()||typeof sheet.animate!=='function'){
      finishSheetClose();return;
    }
    if(closingAnimation)return;
    const height=sheet.getBoundingClientRect().height;
    const animation=sheet.animate([{height:height+'px'},{height:'0px'}],
      {duration:180,easing:'ease-in',fill:'forwards'});
    closingAnimation=animation;
    animation.finished.then(()=>{
      if(closingAnimation===animation)finishSheetClose();
    }).catch(()=>{});
  }
  // Enter in an advanced setting must not submit the underlying paid form.
  // The modal buttons are all type=button and the textareas retain newlines.
  document.getElementById('dp-form').addEventListener('submit',event=>{
    if(sheet.open){event.preventDefault();event.stopImmediatePropagation();}
  },true);
  sheetTrigger.addEventListener('click',()=>openVideoSheet('settings'));
  scriptTrigger.addEventListener('click',()=>openVideoSheet('script'));
  ctaTrigger.addEventListener('click',()=>openVideoSheet('cta'));
  logoTrigger.addEventListener('click',()=>openVideoSheet('logo'));
  sheetClose.addEventListener('click',()=>closeVideoSheet());
  sheetDone.addEventListener('click',()=>closeVideoSheet());
  sheet.addEventListener('cancel',event=>{event.preventDefault();closeVideoSheet();});
  sheet.addEventListener('close',()=>{
    if(sheet.open)return;
    cancelLogoRequest();
    sheetTrigger.setAttribute('aria-expanded','false');
    scriptTrigger.setAttribute('aria-expanded','false');
    ctaTrigger.setAttribute('aria-expanded','false');
    logoTrigger.setAttribute('aria-expanded','false');
    syncScript();syncCTA();syncLogo();
    if(!videoAdvanced.hidden)activeSheetTrigger.focus({preventScroll:true});
  });
  let backdropDown=false;
  sheet.addEventListener('pointerdown',event=>{
    const r=sheet.getBoundingClientRect();
    backdropDown=event.target===sheet&&(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom);
  });
  sheet.addEventListener('click',event=>{
    if(backdropDown&&event.target===sheet)closeVideoSheet();
    backdropDown=false;
  });
  function snapBounds(){
    const available=Math.min(window.innerHeight,window.visualViewport?.height||window.innerHeight);
    return {compact:Math.min(available*.64,560),full:Math.min(available*.92,900)};
  }
  grip.addEventListener('pointerdown',event=>{
    if((event.pointerType!=='touch'&&event.pointerType!=='pen'&&event.pointerType!=='mouse')||event.button!==0||gesture)return;
    // Capture the rendered height before interrupting an animation.
    const height=sheet.getBoundingClientRect().height;
    sheet.classList.add('is-dragging');
    stopClosing();
    sheet.style.height=height+'px';
    gesture={id:event.pointerId,y:event.clientY,height,lastY:event.clientY,lastTime:event.timeStamp,velocity:0,moved:false,snap:sheet.dataset.snap};
    try{grip.setPointerCapture(event.pointerId);}catch(_){/* synthetic pointer */}
  });
  grip.addEventListener('pointermove',event=>{
    if(!gesture||gesture.id!==event.pointerId)return;
    const elapsed=Math.max(1,event.timeStamp-gesture.lastTime);
    gesture.velocity=Math.max(-2.5,Math.min(2.5,(event.clientY-gesture.lastY)/elapsed));
    gesture.lastY=event.clientY;gesture.lastTime=event.timeStamp;
    const delta=event.clientY-gesture.y;
    if(Math.abs(delta)>6)gesture.moved=true;
    const bounds=snapBounds();
    sheet.style.height=Math.max(72,Math.min(bounds.full,gesture.height-delta))+'px';
  });
  function releaseGesture(event,cancelled=false){
    if(!gesture||gesture.id!==event.pointerId)return;
    const g=gesture;
    gesture=null;
    const delta=event.clientY-g.y;
    const moved=g.moved||Math.abs(delta)>6;
    if(moved)suppressClickUntil=performance.now()+350;
    // Freeze the current rendered height, then animate to the chosen snap.
    sheet.classList.remove('is-dragging');
    if(cancelled||!moved){setSnap(g.snap);return;}
    const bounds=snapBounds();
    const velocity=event.timeStamp-g.lastTime<100?g.velocity:0;
    const projected=g.height-delta-velocity*100;
    if(projected<bounds.compact*.66||(g.snap==='compact'&&delta>75)){
      closeVideoSheet();return;
    }
    setSnap(projected>(bounds.compact+bounds.full)/2?'full':'compact');
  }
  grip.addEventListener('pointerup',event=>releaseGesture(event));
  grip.addEventListener('pointercancel',event=>releaseGesture(event,true));
  grip.addEventListener('lostpointercapture',event=>releaseGesture(event,true));
  grip.addEventListener('click',event=>{
    if(event.detail!==0&&performance.now()<suppressClickUntil){event.preventDefault();return;}
    setSnap(sheet.dataset.snap==='full'?'compact':'full');
  });
  screen.addEventListener('keydown',event=>{if(event.key==='Escape'&&!sheet.open&&!panel.hidden){event.preventDefault();dismissInfo(true);}});
  if(formatButtons.some(button=>button.dataset.sgFormat===preferences.lastFormat)){
    chooseFormat(preferences.lastFormat);
  }

  // The current confirmation is inline, never a swipe-open conversation.
  const result=document.getElementById('sg-create-result');
  root.addEventListener('sg:dispatcher:response',()=>{
    requestAnimationFrame(()=>{
      const latest=[...result.querySelectorAll('.dp-msg:not(.dp-typing)')].pop();
      const target=latest?.querySelector('.dp-confirm-actions')?.closest('.dp-confirm') || latest;
      if(!target)return;
      target.setAttribute('tabindex','-1');
      target.scrollIntoView({block:'center',inline:'nearest',behavior:'auto'});
      if(target.querySelector('.dp-confirm-actions'))target.focus({preventScroll:true});
    });
  });
  // Fit the action into the actual unused part of the scrollport. A single
  // margin in normal flow is enough; nested percentage/flex heights can grow
  // the composer past the viewport. Keep small/keyboard views scrollable.
  const scrollport=screen.querySelector('.sg-create-scroll');
  const submit=document.getElementById('dp-send');
  const compactMobile=window.matchMedia('(max-width:780px)');
  let submitGap=0, layoutFrame=0;
  function fitSubmit(){
    layoutFrame=0;
    const compact=compactMobile.matches && screen.dataset.videoMode==='true' &&
      screen.dataset.formatsExpanded==='false' && !root.classList.contains('has-feed');
    let next=0;
    if(compact && submit.getClientRects().length){
      const bounds=scrollport.getBoundingClientRect();
      const visualBottom=window.visualViewport
        ? window.visualViewport.offsetTop+window.visualViewport.height : window.innerHeight;
      const bottom=Math.min(bounds.bottom,visualBottom);
      const currentMargin=parseFloat(getComputedStyle(submit).marginTop)||0;
      const naturalBottom=submit.getBoundingClientRect().bottom+scrollport.scrollTop-currentMargin;
      next=Math.max(0,Math.floor(bottom-naturalBottom-16));
    }
    if(next!==submitGap){
      submitGap=next;
      screen.style.setProperty('--sg-create-submit-gap',next+'px');
    }
  }
  function scheduleSubmitFit(){
    if(!layoutFrame)layoutFrame=requestAnimationFrame(fitSubmit);
  }
  if(typeof ResizeObserver==='function'){
    const observer=new ResizeObserver(scheduleSubmitFit);
    observer.observe(scrollport);
    observer.observe(document.getElementById('dp-form'));
    observer.observe(screen.querySelector('.sg-create-format-selector'));
  }
  const layoutObserver=new MutationObserver(scheduleSubmitFit);
  layoutObserver.observe(screen,{attributes:true,attributeFilter:['data-video-mode','data-formats-expanded']});
  layoutObserver.observe(root,{attributes:true,attributeFilter:['class']});
  window.addEventListener('resize',scheduleSubmitFit);
  window.visualViewport?.addEventListener('resize',scheduleSubmitFit);
  document.fonts?.ready.then(scheduleSubmitFit);
  // Measure the restored compact layout synchronously, before the HTML
  // bootstrap releases its paint gate. Continue observing later resizes.
  fitSubmit();
  scheduleSubmitFit();
  // Only the lower dispatcher composer can submit a request.
  // Settings are read at send time, including immediately after voice transcription.
})();
