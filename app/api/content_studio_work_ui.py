"""Focused task/notification UI layer for the ServGo marketing workspace.

Loaded after the existing ServGo brand typography; avoid overriding the brand.
"""
CSS = r"""
/* v9: one clear route from idea to work-in-progress to result */
.sg-global-status{display:flex;align-items:center;justify-content:flex-end;min-height:44px;margin:0 0 12px;position:relative;z-index:55}
.sg-notifications{position:relative;max-width:100%}
.sg-notifications>summary{display:flex;align-items:center;gap:9px;list-style:none;cursor:pointer;padding:10px 14px;
  background:white;border:1px solid #DEE5EF;border-radius:12px;color:#263B55;font-weight:600;min-height:44px}
.sg-notifications>summary::-webkit-details-marker{display:none}
.sg-notifications>summary:hover,.sg-notifications[open]>summary{background:#F0F4FF;border-color:#C6D6FF}
.sg-notifications>summary:focus-visible{outline:3px solid #8BA4FB;outline-offset:2px}
.sg-notifications>summary>span:first-child{font-size:21px;line-height:1;color:#2F5BEB}
.sg-notify-label{font-size:13px;line-height:1.3;font-weight:600}
.sg-notify-count{display:inline-flex;align-items:center;justify-content:center;
  font-size:12px;min-width:22px;height:22px;border-radius:12px;padding:0 5px;
  background:#2F5BEB;color:#fff}
.sg-notify-count[hidden]{display:none}
.sg-notify-popover{position:absolute;right:0;top:calc(100% + 7px);width:min(390px,calc(100vw - 32px));
  max-height:420px;overflow:auto;z-index:100;background:#fff;
  border:1px solid #E0E6EF;border-radius:15px;padding:17px;
  box-shadow:0 18px 35px rgba(13,27,42,.15)}
.sg-notify-popover>strong{display:block;font-size:15px;font-weight:700;margin:0 0 12px}
.sg-notify-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 12px}
.sg-notify-head strong{font-size:15px;font-weight:700}
.sg-notify-read{border:0;background:#EAF0FF;color:#244DCE;border-radius:9px;padding:7px 11px;font-size:12px;font-weight:600;cursor:pointer}
.sg-notify-read[hidden]{display:none}
.sg-notify-entry{display:block;line-height:1.45;padding:11px 5px;color:#253B54;
  border-top:1px solid #EBEEF3;font-size:13px;text-decoration:none}
.sg-notify-entry:hover{background:#F4F7FD;color:#1F4ED1}
.sg-notify-entry::before{content:"●";color:#2F5BEB;font-size:8px;margin-right:9px;vertical-align:middle}
.sg-notify-entry.sg-notify-error::before{color:#B95842}
.sg-notify-empty{color:#587085;font-size:13px;line-height:1.55;margin:10px 0}
.sg-notify-all{display:block;text-align:center;border-top:1px solid #E5EAF0;
  padding:12px 0 0;color:#2F5BEB;font-weight:600;font-size:13px}
.sg-overview-work{margin:0 0 17px}
.sg-work-tabs{display:flex;flex-wrap:wrap;gap:8px;padding-bottom:14px;border-bottom:1px solid #E5EAF0;margin-bottom:14px}
.sg-work-tabs a{display:inline-flex;align-items:center;min-height:42px;padding:10px 14px;color:#52667B;
  border:1px solid transparent;border-radius:11px;font-size:13px;font-weight:600;text-decoration:none}
.sg-work-tabs a.active{background:#EAF0FF;color:#244DCE;border-color:#D8E3FF}
.sg-work-item{display:flex;align-items:center;min-width:0;gap:14px;padding:16px 10px;
  border-bottom:1px solid #E8EDF2;text-decoration:none;color:inherit}
.sg-work-item:last-child{border-bottom:0}
.sg-work-item:hover{background:#F8FAFD}
.sg-work-item-main{min-width:0;flex:1}
.sg-work-item-main b{display:block;font-size:15px;font-weight:650;color:#263D56;
  line-height:1.42;overflow-wrap:anywhere}
.sg-work-item-main p{font-size:13px;line-height:1.48;color:#5B6E83;margin:5px 0 0}
.sg-work-arrow{color:#8092A6;font-size:18px}
.sg-work-status{display:inline-flex;align-items:center;justify-content:center;
  border-radius:9px;padding:7px 11px;font-size:12px;font-weight:650;line-height:1.35;
  flex-shrink:0;max-width:100%;white-space:normal;text-align:center}
.sg-work-status.sg-work-queued{background:#EDF2FA;color:#385A83}
.sg-work-status.sg-work-running{background:#EAF1FF;color:#204EAE}
.sg-work-status.sg-work-review{background:#FFF3E1;color:#87551B}
.sg-work-status.sg-work-done{background:#E8F5EF;color:#227351}
.sg-work-status.sg-work-error{background:#FFEEEE;color:#A83D4A}
.sg-work-empty{text-align:center;padding:28px 14px}
.sg-work-empty h3{font-size:17px;color:#243D53;margin:0 0 6px}
.sg-work-empty p{font-size:14px;margin:0 0 16px}
.sg-work-detail>h2{font-size:23px;font-weight:700;margin:15px 0 8px;overflow-wrap:anywhere}
.sg-work-detail>p{font-size:14px;line-height:1.6}
.sg-work-steps,.sg-work-results{border-top:1px solid var(--s-line,#E5EAF1);margin:21px 0 0;padding:17px 0 0}
.sg-work-steps h3,.sg-work-results h3{font-size:17px;margin:0 0 10px;font-weight:700}
.sg-work-steps ol{list-style:none;margin:0;padding:0;display:grid;gap:5px}
.sg-work-steps li{display:flex;justify-content:space-between;align-items:center;gap:10px;
  padding:11px 12px;background:var(--s-surface-2,#F7F9FC);border:1px solid var(--s-line,#E8EDF2);border-radius:10px;font-size:13px;color:var(--s-text,#344D64)}
.sg-work-steps li span{min-width:0;overflow-wrap:anywhere}
.sg-work-steps li b{font-weight:600;white-space:nowrap;color:var(--s-text,#335D92)}
.sg-work-result{display:flex;justify-content:space-between;align-items:center;gap:12px;
  border:1px solid var(--s-line,#E1E7F0);border-radius:11px;padding:12px 14px;margin:9px 0;
  color:var(--s-accent,#234D9E);text-decoration:none}
.sg-work-result>div{display:grid;gap:5px;min-width:0}
.sg-work-result span{font-size:12px;font-weight:600}
.sg-work-result b{font-size:14px;line-height:1.45;font-weight:650;color:#283E55;overflow-wrap:anywhere}
.sg-work-result>span{white-space:nowrap}
.sg-work-refresh{border-radius:10px;background:#EEF4FF;border:1px solid #D8E6FA;
  padding:12px 14px;color:#365B8A!important;font-size:13px!important}
/* Retry is deliberately a two-step owner action, never a one-tap paid call. */
.sg-work-retry-confirm{margin:15px 0;padding:0 13px;
  border:1px solid var(--s-line-2,#D8E2EE);border-radius:12px;
  background:var(--s-surface-2,#F7F9FC);color:var(--s-text,#263D56)}
.sg-work-retry-confirm>summary{display:flex;align-items:center;min-height:44px;
  cursor:pointer;font-size:14px;font-weight:650;line-height:1.45}
.sg-work-retry-confirm>summary:focus-visible{
  outline:2px solid var(--s-accent,#3478D6);outline-offset:3px}
.sg-work-retry-body{padding:0 0 14px;display:grid;gap:12px}
.sg-work-retry-body p{margin:0;color:var(--s-text-2,#465B72);
  line-height:1.55;font-size:13px}
.sg-work-retry-body form{display:grid;gap:12px}
.sg-work-retry-consent{display:flex;align-items:center;gap:10px;
  min-height:44px;font-size:13px;line-height:1.45;cursor:pointer}
.sg-work-retry-consent input{appearance:auto;width:21px;height:21px;
  flex:none;accent-color:var(--s-accent,#3478D6)}
.sg-work-retry-consent span{min-width:0;overflow-wrap:anywhere}
.sg-work-retry-body button{min-height:44px;white-space:normal;text-align:center}

.sg-create-work-link{padding:10px 0 4px;font-size:13px}
.sg-create-work-link a{color:#2F5BEB;font-weight:600}
.sg-side-extras{border-top:1px solid #E9EEF2;margin-top:15px;padding:9px 0 0}
.sg-side-extras>summary{font-size:12px;line-height:1.5;font-weight:600;color:#5B6C80;
  cursor:pointer;padding:12px 9px;border-radius:9px;list-style:none}
.sg-side-extras>summary::before{content:"▸";margin-right:8px;color:#3767DE}
.sg-side-extras[open]>summary::before{content:"▾"}
.sg-side-extras>summary::-webkit-details-marker{display:none}
.sg-side-extras>summary:hover{background:#F1F5FB}
.sg-side-extras .nav{padding:6px 0}
.sg-side-extras .nav a{font-size:12px}
.sg-work-list{min-height:90px}
.sg-legacy-details{margin-top:10px}
.sg-dashboard-extra{margin-top:8px;background:#FAFBFD}
.sg-dashboard-extra>summary{font-size:14px;font-weight:600;padding:12px}
.sg-dashboard-extra .sg-priority-strip{margin:16px 0}
.sg-dashboard-extra .sg-quick-links{margin:0 0 16px}
.sg-dashboard-extra .sg-dashboard-feed{margin:13px 0}
.sg-rendered-article{max-width:790px;margin:0 auto;color:#23384D;font-size:16px;line-height:1.76;overflow-wrap:anywhere}
.sg-rendered-article h2{font-size:24px;margin:26px 0 12px;line-height:1.3}
.sg-rendered-article h3{font-size:20px;margin:22px 0 11px;line-height:1.38}
.sg-rendered-article h4{font-size:18px;margin:19px 0 9px;line-height:1.42}
.sg-rendered-article p{font-size:16px;line-height:1.76;color:#263A51;margin:11px 0}
.sg-rendered-article ul,.sg-rendered-article ol{padding-left:26px;margin:13px 0 19px}
.sg-rendered-article li{font-size:16px;margin:7px 0;line-height:1.7}
.sg-rendered-article blockquote{border-left:3px solid #8BA8EE;padding:9px 16px;background:#F3F6FF;border-radius:0 9px 9px 0;color:#405B77}
.sg-rendered-article code{background:#F0F3F7;padding:2px 4px;border-radius:5px;font-size:14px}
.sg-rendered-article pre{max-width:100%;overflow:auto;padding:14px;border-radius:11px;background:#F2F5F8}
.sg-rendered-article a{color:#2556DF;text-decoration:underline}
.sg-video-file video{width:100%;max-width:410px;max-height:650px;display:block;border-radius:14px;background:#101820;margin:17px auto}
.sg-video-file .sg-inline-actions{gap:9px;margin:20px 0}

.sg-animator-top{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:20px;
  align-items:center;margin:0 0 17px;padding:22px 24px}
.sg-animator-top h2{font-size:20px;margin:6px 0}
.sg-animator-top p{max-width:620px;margin:6px 0}
.sg-animator-top small{display:block;color:#51657A;font-size:12px;line-height:1.45;margin-top:6px}
.sg-animator-top .btn{min-width:225px;max-width:260px}
@media(max-width:660px){
 .sg-animator-top{grid-template-columns:1fr;gap:12px;padding:18px 16px}
 .sg-animator-top h2{font-size:18px}
 .sg-animator-top .btn{max-width:none;width:100%;margin:0}
}
.sg-animator-entry{border:1px solid #DDE6FB;background:#F8FAFF}
.sg-animator-entry h2{font-size:18px;line-height:1.35;margin:8px 0}
.sg-animator-entry p{font-size:13px;line-height:1.55;margin:9px 0}
.sg-animator-entry .btn{display:inline-flex;width:100%;align-items:center;justify-content:center;margin-top:12px}
.sg-inline-more{position:relative;align-self:center}
.sg-inline-more>summary{list-style:none;cursor:pointer;border:1px solid #DFE7F1;
  min-height:42px;border-radius:10px;padding:10px 12px;font-size:12px;font-weight:600;color:#34527B;background:#fff}
.sg-inline-more>summary::-webkit-details-marker{display:none}
.sg-inline-more>summary:hover{background:#F2F6FF}
.sg-inline-more>div{position:absolute;top:calc(100% + 7px);right:0;z-index:80;
  width:min(260px,calc(100vw - 24px));border-radius:12px;display:grid;gap:3px;
  padding:9px;background:#fff;border:1px solid #E2E8F2;
  box-shadow:0 15px 30px rgba(13,27,42,.12)}
.sg-inline-more>div>a{display:block;padding:9px 11px;text-decoration:none;
  font-size:13px;color:#354F6B;border-radius:8px;min-height:38px}
.sg-inline-more>div>a:hover{background:#EEF3FF;color:#214AC3}
@media(max-width:920px){
 .sg-global-status{margin:0 0 10px;min-height:42px}
 .sg-notifications>summary{padding:8px 13px}
 .sg-work-item{padding:14px 2px;gap:8px;flex-wrap:wrap}
 .sg-work-item-main{flex:1 1 calc(100% - 20px)}
 .sg-work-status{margin-top:5px}
 .sg-work-arrow{margin:3px 0 0 auto}
 .sg-work-item-main b{font-size:14px}
 .sg-work-item-main p{font-size:13px}
 .sg-work-tabs{gap:3px}
 .sg-work-tabs a{padding:9px 10px;font-size:12px}
 .sg-work-detail{padding:19px 16px}
 .sg-work-detail>h2{font-size:20px}
 .sg-notify-popover{width:min(375px,calc(100vw - 25px))}
 .sg-work-result{flex-wrap:wrap}
}

/* Scoped SEO task progress: avoid a fake article / publish CTA. */
.sg-seo-task-detail .sg-work-results ul{list-style:disc;padding-left:22px;
  margin:9px 0;display:grid;gap:8px}
.sg-seo-task-detail .sg-work-results li{line-height:1.5;
  color:var(--s-text,#263D56);overflow-wrap:anywhere}
.sg-seo-task-stage{margin:10px 0;font-size:14px;
  color:var(--s-text-muted,#587085)}
.sg-seo-task-muted{margin:15px 0;color:var(--s-text-muted,#587085)}
.sg-seo-task-error,.sg-work-failure{padding:11px 13px;margin:12px 0;border:1px solid var(--s-line,#DFE7F0);
  border-radius:10px;color:var(--s-text,#263D56);background:var(--s-surface-2,#F6F8FB)}
.sg-seo-task-actions{display:flex;flex-wrap:wrap;gap:12px;
  align-items:center;margin-top:20px}
.sg-seo-task-actions .btn,.sg-seo-task-actions .sg-mini-link{
  min-height:44px;display:inline-flex;align-items:center;justify-content:center}
@media(max-width:520px){.sg-seo-task-actions .btn{width:100%}}

/* Finished work: keep the result above technical history. */
.sg-work-steps-collapsible>summary{min-height:44px;display:flex;align-items:center;
  cursor:pointer;font-size:17px;font-weight:700;color:var(--s-text,var(--text,#263D56))}
.sg-work-steps-collapsible>summary:focus-visible{outline:2px solid var(--s-accent,var(--blue,#2F5BEB));
  outline-offset:3px;border-radius:7px}
.sg-work-steps-collapsible[open]>ol{margin-top:10px}

/* Filter and pagination are part of the document, not extra fixed bars. */
.sg-work-board .sg-work-search{display:grid;grid-template-columns:minmax(0,1fr) minmax(112px,auto) minmax(122px,auto) auto;
  align-items:center;gap:8px;margin:0 0 13px;min-width:0}
.sg-work-board .sg-work-search-label{position:absolute;width:1px;height:1px;
  padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.sg-work-board .sg-work-search input,.sg-work-board .sg-work-search select{
  box-sizing:border-box;min-height:44px;min-width:0;width:100%;font:inherit;
  padding:10px 12px;border-radius:10px;border:1px solid var(--s-line,#DDE5EE);
  background:var(--s-surface,#fff);color:var(--s-text,#24364F)}
.sg-work-board .sg-work-search input:focus-visible,.sg-work-board .sg-work-search select:focus-visible{
  outline:2px solid var(--s-accent,#2F5BEB);outline-offset:2px}
.sg-work-board .sg-work-search .btn{box-sizing:border-box;min-height:44px;white-space:nowrap}
.sg-work-board .sg-work-tab-count{font-variant-numeric:tabular-nums;opacity:.72;
  font-size:11px;margin-left:4px}
.sg-work-board .sg-work-pagination{display:flex;flex-wrap:wrap;align-items:center;
  justify-content:space-between;gap:10px;margin-top:16px;padding:12px 0 0;
  border-top:1px solid var(--s-line,#DFE7F0)}
.sg-work-board .sg-work-page-summary{font-size:12px;color:var(--s-text-muted,#587085)}
.sg-work-board .sg-work-page-links{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.sg-work-board .sg-work-page-links a,.sg-work-board .sg-work-update{display:inline-flex;
  box-sizing:border-box;align-items:center;justify-content:center;min-height:44px;
  border-radius:10px;padding:9px 12px;border:1px solid var(--s-line,#DFE7F0);
  text-decoration:none;font-size:13px;color:var(--s-text,#263D56);
  background:var(--s-surface,#fff);cursor:pointer}
.sg-work-board .sg-work-page-links a:focus-visible,.sg-work-board .sg-work-update:focus-visible{
  outline:2px solid var(--s-accent,#2F5BEB);outline-offset:2px}
.sg-work-board .sg-work-page-links>span{font-size:12px;white-space:nowrap;
  color:var(--s-text-muted,#587085)}
.sg-work-board .sg-work-update{margin-bottom:10px;width:100%;font-weight:600}
.sg-work-board .sg-work-update[hidden]{display:none}
@media(max-width:880px){
  .sg-work-board .sg-work-search{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}
  .sg-work-board .sg-work-search input{grid-column:1 / -1}
  .sg-work-board .sg-work-search select{min-width:0}
  .sg-work-board .sg-work-search .btn{grid-column:1 / -1}
}
@media(max-width:520px){
  .sg-work-board .sg-work-pagination{gap:7px}
}

/* Context-only desktop rail. The primary card remains an ordinary link. */
.sg-work-board .sg-has-task-peek{position:relative}
.sg-work-board .sg-has-task-peek .sg-work-item-foot{
  min-height:44px;padding-right:101px}
.sg-work-board .sg-task-peek-action{
  box-sizing:border-box;position:absolute;right:12px;bottom:12px;
  display:inline-flex;align-items:center;justify-content:center;
  min-height:44px;min-width:86px;padding:9px 10px;border:1px solid var(--s-line,#DDE5EE);
  border-radius:10px;background:var(--s-surface-2,#F4F7FB);
  color:var(--s-text,#263D56);font-family:inherit;font-size:12px;
  font-weight:600;line-height:1.3;cursor:pointer}
.sg-work-board .sg-task-peek-action[aria-pressed="true"]{
  border-color:var(--s-accent,#2F5BEB);color:var(--s-accent,#2F5BEB)}
.sg-work-board .sg-task-peek-action:focus-visible{
  outline:2px solid var(--s-accent,#2F5BEB);outline-offset:2px}
.sg-work-preview{min-width:0;padding:16px 14px;
  border:1px solid var(--s-line,#DFE7F0);border-radius:15px;
  background:var(--s-surface,#fff)}
.sg-work-preview-announcement{position:absolute;width:1px;height:1px;
  margin:-1px;padding:0;overflow:hidden;clip:rect(0,0,0,0);
  white-space:nowrap;border:0}
.sg-work-preview-hint{color:var(--s-text-muted,#587085);
  font-size:13px;line-height:1.65;margin:0}
.sg-work-preview-detail{display:grid;gap:10px;min-width:0}
.sg-work-preview-detail[hidden],.sg-work-preview-hint[hidden]{display:none}
.sg-work-preview-kind{font-size:12px;font-weight:650;color:var(--s-text-muted,#587085)}
.sg-work-preview-detail h3{font-size:16px;font-weight:700;line-height:1.45;
  overflow-wrap:anywhere;margin:0;color:var(--s-text,#263D56)}
.sg-work-preview-status{font-size:12px;font-weight:650;
  color:var(--s-accent,#2F5BEB)}
.sg-work-preview-detail p{font-size:13px;line-height:1.6;
  margin:0;color:var(--s-text-muted,#587085);overflow-wrap:anywhere}
.sg-work-preview-detail .sg-work-preview-date{font-size:11px}
.sg-work-preview-detail .btn{display:inline-flex;align-items:center;
  justify-content:center;min-height:44px;margin-top:6px}
@media(max-width:1080px){
  .sg-work-board .sg-task-peek-action{display:none!important}
  .sg-work-board .sg-has-task-peek .sg-work-item-foot{min-height:0;padding-right:0}
}

/* Tasks page: compact, content-first cards, adaptive without a second toolbar. */
.sg-work-board .sg-work-toolbar{display:flex;justify-content:space-between;
  gap:14px;align-items:center;margin-bottom:12px}
.sg-work-board .sg-work-toolbar p{max-width:630px;margin:0;line-height:1.5;
  color:var(--s-text-muted,var(--muted,#587085));font-size:13px}
.sg-work-board .sg-work-toolbar .btn{flex-shrink:0;min-height:44px;display:inline-flex;
  align-items:center;justify-content:center}
.sg-work-board .sg-work-tabs{display:flex;flex-wrap:nowrap;gap:6px;
  max-width:100%;overflow-x:auto;overscroll-behavior-inline:contain;
  scrollbar-width:thin;scroll-padding-inline:12px;
  padding:0 0 12px;margin:0 0 14px}
.sg-work-board .sg-work-tabs a{flex:0 0 auto;white-space:nowrap;min-height:44px;
  padding:11px 14px;border-radius:10px;border:1px solid transparent;
  text-decoration:none}
.sg-work-board .sg-work-tabs a.active{border-color:var(--s-line,var(--line,#D8E3FF));
  border-bottom:2px solid var(--s-accent,var(--blue,#2F5BEB))}
.sg-work-board .sg-work-list{display:grid;gap:9px;min-width:0}
.sg-work-board .sg-resource-widget{min-width:0;overflow:visible;
  border:1px solid var(--s-line,var(--line,#DFE7F0));
  border-radius:14px;background:var(--s-surface,var(--card,#fff))}
.sg-work-board .sg-work-item{display:block;box-sizing:border-box;
  min-height:104px;padding:14px 16px;border:0;border-radius:14px;
  text-decoration:none;color:var(--s-text,var(--text,#263D56))}
.sg-work-board .sg-work-item:hover{background:var(--s-surface-2,var(--tint,#F6F9FC))}
.sg-work-board .sg-work-item:focus-visible{outline:3px solid var(--s-accent,var(--blue,#2F5BEB));
  outline-offset:2px}
.sg-work-board .sg-work-item-head,.sg-work-board .sg-work-item-foot{display:flex;
  align-items:center;justify-content:space-between;gap:12px;min-width:0}
.sg-work-board .sg-work-kind{font-size:12px;line-height:1.4;
  color:var(--s-text-muted,var(--muted,#587085));font-weight:600}
.sg-work-board .sg-work-item-main{display:grid;gap:4px;margin-top:9px;min-width:0}
.sg-work-board .sg-work-item-main b{font-size:15px;line-height:1.42;
  font-weight:650;color:var(--s-text,var(--text,#263D56));overflow-wrap:break-word}
.sg-work-board .sg-work-summary{font-size:13px;line-height:1.5;
  color:var(--s-text-muted,var(--muted,#587085));overflow-wrap:break-word}
.sg-work-board .sg-work-item-foot{margin-top:11px;font-size:12px;
  color:var(--s-text-muted,var(--muted,#587085))}
.sg-work-board .sg-work-open{color:var(--s-accent,var(--blue,#2F5BEB));font-weight:650;
  white-space:nowrap;margin-left:auto}
.sg-work-board .sg-work-status{margin:0;max-width:60%;flex-shrink:0}
@media(max-width:660px){
  .sg-work-board .sg-work-toolbar p{font-size:12px}
  .sg-work-board .sg-work-toolbar .btn{padding-inline:13px}
  .sg-work-board .sg-work-item{padding:12px 13px}
  .sg-work-board .sg-work-item-head{align-items:flex-start}
  .sg-work-board .sg-work-status{font-size:11px;max-width:64%}
  .sg-work-board .sg-work-item-main b{font-size:14px}
  .sg-work-board .sg-work-tabs{margin-inline:-2px}
}
@media(max-width:360px){
  /* 320px phones: do not squeeze two long filters or a primary CTA
     next to descriptive text. These controls stay 44px minimum. */
  .sg-work-board .sg-work-toolbar{flex-direction:column;align-items:stretch;gap:9px}
  .sg-work-board .sg-work-toolbar .btn{width:100%}
  .sg-work-board .sg-work-search{grid-template-columns:minmax(0,1fr)}
  .sg-work-board .sg-work-search :is(input,select,.btn){grid-column:1/-1}
  .sg-work-board .sg-work-item-head{flex-wrap:wrap;justify-content:flex-start;gap:7px}
  .sg-work-board .sg-work-kind{min-width:0;overflow-wrap:anywhere}
  .sg-work-board .sg-work-status{max-width:100%;min-width:0;overflow-wrap:anywhere}
}
@media(prefers-reduced-motion:reduce){
  .sg-work-board .sg-work-item{transition:none}
}

/* Approved Tasks prototype: scoped to the real task board, not the global shell.
   Existing routes, pagination, status labels and confirmation forms are retained. */
.sg-task-compact.sg-work-board,
body[data-growth-design="v4"] .route-content .sg-task-compact.sg-work-board{background:transparent;border:0;box-shadow:none;padding:0}
body[data-growth-design="v4"] .sg-task-compact.sg-work-board .sg-work-tabs a.active{
  background:transparent;color:var(--s-text);border-color:transparent;border-bottom-color:var(--s-accent)
}
@media(min-width:1440px){
  body[data-growth-design="v4"] .shell:has(.sg-task-compact){--asidew:380px}
}
.sg-task-compact .sg-work-toolbar{justify-content:flex-end;margin-bottom:8px}
.sg-task-compact .sg-work-toolbar .btn{width:auto;border-radius:14px}
.sg-task-compact .sg-work-search{position:relative;display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:8px;margin-bottom:6px}
.sg-task-compact .sg-work-search input[type="search"]{grid-column:auto;border:1px solid var(--s-line,#DDE5EE);border-radius:14px;background:var(--s-surface-2,#F4F7FB)}
.sg-task-compact .sg-work-search .sg-task-search-submit{grid-column:auto;border-radius:14px;padding:8px 12px}
.sg-task-compact .sg-task-filters{margin:0;min-width:0}
.sg-task-compact .sg-task-filters>summary{display:flex;align-items:center;justify-content:center;gap:6px;min-height:44px;min-width:44px;padding:8px 10px;box-sizing:border-box;cursor:pointer;list-style:none;border-radius:14px;background:var(--s-surface-2,#F4F7FB);color:var(--s-text,#263D56);font-size:13px;font-weight:600}
.sg-task-compact .sg-task-filters>summary::-webkit-details-marker{display:none}
.sg-task-compact .sg-task-filters>summary:focus-visible,.sg-task-compact .sg-task-chips a:focus-visible{outline:2px solid var(--s-accent,#2F5BEB);outline-offset:2px}
.sg-task-compact .sg-task-filter-count{font-variant-numeric:tabular-nums;color:var(--s-accent,#2F5BEB)}
.sg-task-compact .sg-task-filter-panel{position:absolute;z-index:65;right:0;top:calc(100% + 6px);width:min(330px,100%);box-sizing:border-box;display:grid;gap:8px;padding:16px;border:1px solid var(--s-line,#DDE5EE);border-radius:16px;background:var(--s-surface,#fff);color:var(--s-text,#263D56);box-shadow:0 12px 30px rgba(13,27,42,.16)}
.sg-task-compact .sg-task-filters:not([open]) .sg-task-filter-panel{display:none}
.sg-task-compact .sg-task-filter-panel label{font-size:13px;font-weight:600}
.sg-task-filter-close{display:flex;align-items:center;justify-content:center;min-height:44px;width:100%;border:0;border-radius:12px;background:var(--s-surface-2,#F4F7FB);color:var(--s-text,#263D56);font:inherit;font-weight:600;cursor:pointer;touch-action:none}
.sg-task-filter-close:focus-visible,.sg-task-return:focus-visible{outline:2px solid var(--s-accent,#2F5BEB);outline-offset:2px}
.sg-task-return{display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:8px 12px;margin:0 0 8px;border-radius:12px;color:var(--s-accent-press,var(--s-accent,#2F5BEB));font-weight:600;text-decoration:none}
.sg-task-return span{font-size:20px;line-height:1}
@media(max-width:780px){
 .sg-task-return{margin:0 0 8px;padding-inline:0}
 .sg-work-detail{min-width:0}
 .sg-work-detail .sg-work-result{min-height:44px}
}

.sg-task-compact .sg-task-filter-actions{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:8px}
.sg-task-compact .sg-task-chip-reset{display:inline-flex;align-items:center;min-height:44px;color:var(--s-accent,#2F5BEB);font-weight:600;text-decoration:none}
.sg-task-compact .sg-task-chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 8px;align-items:center}
.sg-task-compact .sg-task-chip{display:inline-flex;align-items:center;gap:6px;min-height:44px;max-width:100%;padding:6px 10px;border-radius:14px;background:var(--s-surface-2,#F4F7FB);color:var(--s-text,#263D56);font-size:13px;text-decoration:none;overflow-wrap:anywhere}
.sg-task-compact .sg-work-tabs{gap:12px;padding:0;margin:0 0 8px;border-bottom:1px solid var(--s-line,#DFE7F0)}
.sg-task-compact .sg-work-tabs a{background:transparent;border:0;border-bottom:2px solid transparent;border-radius:0;padding:10px 4px;color:var(--s-muted,#587085)}
.sg-task-compact .sg-work-tabs a.active{background:transparent;color:var(--s-text,#263D56);border-bottom-color:var(--s-accent,#2F5BEB)}
.sg-task-compact .sg-work-list{gap:0}
.sg-task-compact .sg-work-list .sg-resource-widget{border:0;border-bottom:1px solid var(--s-line,#DFE7F0);border-radius:0;background:transparent;box-shadow:none}
.sg-task-compact .sg-work-item{display:grid;grid-template-columns:24px minmax(0,1fr);column-gap:12px;row-gap:3px;min-height:0;padding:12px 8px;border-radius:12px}
.sg-task-compact .sg-work-state-icon{grid-column:1;grid-row:1 / 4;align-self:start;display:grid;place-items:center;width:22px;height:22px;font-size:20px;line-height:1;font-weight:600;color:var(--s-muted,#587085)}
.sg-task-compact .sg-work-icon-running{color:var(--s-accent,#2F5BEB)}
.sg-task-compact .sg-work-icon-review{color:var(--s-warning,#9B651B)}
.sg-task-compact .sg-work-icon-done{color:var(--s-success,#227351)}
.sg-task-compact .sg-work-icon-error{color:var(--s-danger,#A83D4A)}
.sg-task-compact .sg-work-item-head,.sg-task-compact .sg-work-item-main,.sg-task-compact .sg-work-item-foot{grid-column:2;min-width:0;margin:0}
.sg-task-compact .sg-work-item-head{align-items:center;gap:6px}
.sg-task-compact .sg-work-status{padding:3px 6px;font-size:11px;max-width:65%}
.sg-task-compact .sg-work-item-main b{font-size:15px;line-height:1.4}
.sg-task-compact .sg-work-summary{font-size:13px;line-height:1.45}
.sg-task-compact .sg-work-item-foot{font-size:12px}
.sg-task-compact .sg-work-open{display:none}
.sg-task-compact .sg-has-task-peek .sg-work-item-foot{min-height:44px;padding-right:98px}
.sg-task-compact .sg-task-peek-action{bottom:8px;right:8px}
.sg-task-compact .sg-resource-widget:has(.sg-task-peek-action[aria-pressed="true"]),
.sg-task-compact .sg-resource-widget:has(.sg-work-item[aria-current="true"]){background:var(--s-surface-2,#F4F7FB)}
.sg-work-preview-extra{display:grid;gap:12px;min-width:0}
.sg-work-preview-extra[hidden]{display:none}
.sg-work-preview-extra h4{font-size:13px;font-weight:650;margin:0 0 6px}
.sg-work-preview-extra ul{display:grid;gap:5px;list-style:none;padding:0;margin:0}
.sg-work-preview-extra li{padding:7px 9px;border-radius:8px;background:var(--s-surface-2,#F4F7FB);font-size:13px;overflow-wrap:anywhere}
.sg-work-preview-extra li a{display:block;color:var(--s-accent-press,var(--s-accent,#2F5BEB));text-decoration:none;padding:5px 0}
.sg-work-preview-extra details>summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-size:13px;font-weight:600}
.sg-work-preview-extra .sg-preview-error{border-inline-start:3px solid var(--s-danger,#A83D4A);padding:10px;background:var(--s-surface-2,#F4F7FB);border-radius:8px}
.sg-work-preview-extra .sg-preview-result-empty{font-size:13px}
.sg-work-preview-extra li a:focus-visible,.sg-work-preview-extra summary:focus-visible{outline:2px solid var(--s-accent,#2F5BEB);outline-offset:2px}
@media(max-width:1080px){.sg-task-compact .sg-has-task-peek .sg-work-item-foot{min-height:0;padding-right:0}}
@media(max-width:660px){.sg-task-compact .sg-task-filter-label{display:none}
 .sg-task-compact .sg-task-filters>summary{padding:8px}
 .sg-task-compact .sg-work-item{padding:12px 5px;column-gap:8px}
 .sg-task-compact .sg-work-item-main b{font-size:15px}
 .sg-task-compact .sg-work-toolbar{flex-direction:row;align-items:center}
}
@media(max-width:780px){
 .sg-task-compact .sg-task-filter-panel{position:fixed;top:auto;bottom:calc(env(safe-area-inset-bottom,0px) + 72px);left:12px;right:12px;width:auto;max-height:65vh;max-height:65dvh;overflow:auto;overscroll-behavior:contain}
}
@media(hover:none),(pointer:coarse){
 .sg-task-compact .sg-work-item:hover:not([aria-current="true"]){background:transparent}
 .sg-work-board.sg-task-compact .btn:hover{transform:none}
 body[data-growth-design="v4"] .sg-task-compact .sg-work-tabs a:hover:not(.active){background:transparent;color:var(--s-muted,#587085)}
}

/* Original approved HTML prototype: its search, row, and bottom-sheet
   geometry, scoped to Tasks. Keep the platform-wide company/navigation shell. */
main:has(.sg-task-compact) > .v4-module-head,
main:has(.sg-task-compact) > .route-page-head,
main:has(.sg-task-compact) > .topbar{display:none!important}
.sg-work-board.sg-task-compact .sg-work-toolbar{display:flex;flex-direction:row;align-items:center;justify-content:space-between;gap:8px;margin:0 0 8px;padding:0}
.sg-work-board.sg-task-compact{box-sizing:border-box;min-width:0;max-width:100%;width:100%;font:15px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--s-text,#0e1a30)}
/* Constrain intrinsic widths, not document overflow. Long task names, dates
   and nowrap summaries must not enlarge an implicit grid column. */
main:has(.sg-task-compact),main:has(.sg-task-compact)>.route-content{min-width:0;max-width:100%;box-sizing:border-box}
.sg-work-board.sg-task-compact .sg-work-list{grid-template-columns:minmax(0,1fr)}
.sg-work-board.sg-task-compact .sg-work-list>.sg-resource-widget,
.sg-work-board.sg-task-compact .sg-work-item-main,
.sg-work-board.sg-task-compact .sg-work-search,
.sg-work-board.sg-task-compact .sg-work-tabs{min-width:0;max-width:100%;box-sizing:border-box}

.sg-work-board.sg-task-compact .sg-work-toolbar h1{min-width:0;overflow-wrap:anywhere;color:var(--s-text,#0e1a30);font-size:26px;line-height:1.2;font-weight:700;letter-spacing:-.025em;margin:0;flex:1}
.sg-work-board.sg-task-compact .sg-work-toolbar .btn{width:auto;min-height:44px;height:44px;border-radius:14px;padding:0 16px;font-size:15px;font-weight:600}
.sg-work-board.sg-task-compact .sg-work-search.sg-task-prototype-search{display:flex;align-items:center;gap:8px;margin:8px 0 6px}
.sg-work-board.sg-task-compact .sg-task-search-field{display:flex;align-items:center;gap:0;flex:1;min-width:0;height:44px;border-radius:14px;background:var(--s-surface-2,#e9eef7);color:var(--s-muted,#5b6985);overflow:hidden}
.sg-work-board.sg-task-compact .sg-task-search-field input[type=search]{flex:1;width:0;min-width:0;height:44px;min-height:44px;padding:0 8px 0 0;border:0!important;box-shadow:none!important;border-radius:0;background:transparent!important;font:15px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--s-text,#0e1a30)}
.sg-work-board.sg-task-compact .sg-task-search-icon{display:grid;place-items:center;flex:none;width:44px;height:44px;border:0;background:transparent;color:inherit;padding:0;cursor:pointer}
.sg-work-board.sg-task-compact .sg-task-filters>summary{position:relative;width:44px;height:44px;min-height:44px;min-width:44px;padding:0;border:0;border-radius:14px;background:var(--s-surface-2,#e9eef7)}
.sg-work-board.sg-task-compact .sg-task-filter-label{display:none}
.sg-work-board.sg-task-compact .sg-task-filter-count{position:absolute;top:3px;right:3px;min-width:16px;height:16px;display:grid;place-items:center;border-radius:8px;background:var(--s-accent,#2f6df6);color:var(--s-accent-ink,#fff);font-size:10px}
.sg-work-board.sg-task-compact .sg-task-filter-backdrop{position:fixed;inset:0;z-index:190;background:rgba(5,10,20,.5)}
.sg-work-board.sg-task-compact .sg-task-filters:not([open]) .sg-task-filter-backdrop{display:none}
.sg-work-board.sg-task-compact .sg-task-filter-panel{position:fixed;inset:auto 0 0;z-index:191;display:block;width:min(520px,100%);max-width:100%;margin:auto;box-sizing:border-box;max-height:85vh;max-height:85dvh;overflow-y:auto;overscroll-behavior:contain;border:0;border-radius:24px 24px 0 0;padding:10px 16px calc(env(safe-area-inset-bottom,0px) + 16px);background:var(--s-surface,#fff);color:var(--s-text,#0e1a30);box-shadow:none}
.sg-work-board.sg-task-compact .sg-task-filters:not([open]) .sg-task-filter-panel{display:none}
 .sg-work-board.sg-task-compact .sg-task-filter-close{display:grid;place-items:center;width:100%;height:44px;min-height:44px;padding:0;border:0;background:transparent!important;border-radius:8px}
.sg-work-board.sg-task-compact .sg-task-filter-close span{width:40px;height:4px;border-radius:2px;background:var(--s-line,#dde4f0)}
html.sg-task-sheet-open{overflow:hidden;overscroll-behavior:none;scrollbar-gutter:stable}
.sg-work-board.sg-task-compact .sg-task-filter-panel h3{font-size:19px;line-height:1.3;font-weight:700;margin:0 0 4px}
.sg-work-board.sg-task-compact .sg-task-filter-group{border:0;min-width:0;margin:16px 0 0;padding:0}
.sg-work-board.sg-task-compact .sg-task-filter-group legend{font-size:13px;font-weight:600;color:var(--s-muted,#5b6985);padding:0;margin:0 0 8px}
.sg-work-board.sg-task-compact .sg-task-options{display:flex;flex-wrap:wrap;gap:8px}
.sg-work-board.sg-task-compact .sg-task-option{position:relative;display:inline-flex;flex:none;align-items:center;cursor:pointer;min-width:0;margin:0;font:inherit}
.sg-work-board.sg-task-compact .sg-task-option input[type=radio]{position:absolute!important;width:1px!important;height:1px!important;min-width:0!important;min-height:0!important;margin:0!important;padding:0!important;opacity:0!important;clip-path:inset(50%);overflow:hidden}
.sg-work-board.sg-task-compact .sg-task-option span{display:flex;align-items:center;justify-content:center;min-height:44px;padding:0 14px;border:0;border-radius:12px;background:var(--s-surface-2,#e9eef7);color:var(--s-text,#0e1a30);font-size:14px;font-weight:400;line-height:1.3}
.sg-work-board.sg-task-compact .sg-task-option input:checked+span{background:var(--s-accent-press,#2f6df6);color:var(--s-accent-ink,#fff);font-weight:600}
.sg-work-board.sg-task-compact .sg-task-option input:focus-visible+span{outline:2px solid var(--s-accent,#2f6df6);outline-offset:2px}
.sg-work-board.sg-task-compact .sg-task-filter-actions{display:flex;align-items:center;gap:8px;margin-top:14px}
.sg-work-board.sg-task-compact .sg-task-filter-actions .btn{flex:1;min-height:44px;border-radius:12px}
.sg-work-board.sg-task-compact .sg-task-filter-actions .sg-task-chip-reset{min-height:44px;padding:0 16px;border-radius:12px;background:var(--s-surface-2,#e9eef7);color:var(--s-text,#0e1a30)}
.sg-work-board.sg-task-compact .sg-task-search-field:focus-within{outline:2px solid var(--s-accent,#2f6df6);outline-offset:2px}
.sg-work-board.sg-task-compact .sg-task-option{max-width:100%}
.sg-work-board.sg-task-compact .sg-task-option span{overflow-wrap:anywhere;max-width:100%}

.sg-work-board.sg-task-compact .sg-work-tabs{gap:18px;margin:6px 0 0;padding:0;scrollbar-width:none;border-bottom:1px solid var(--s-line,#dde4f0)}
.sg-work-board.sg-task-compact .sg-work-tabs::-webkit-scrollbar{display:none}
.sg-work-board.sg-task-compact .sg-work-tabs a{height:44px;min-height:44px;display:flex;align-items:center;gap:6px;padding:0;border:0;border-bottom:2px solid transparent;font-size:14px;font-weight:600;white-space:nowrap}
.sg-work-board.sg-task-compact .sg-work-tabs a.active{border-bottom-color:var(--s-accent,#2f6df6)}
.sg-work-board.sg-task-compact .sg-work-tab-count{font-size:12px;margin:0}
.sg-work-board.sg-task-compact .sg-work-item{position:relative;width:100%;max-width:100%;grid-template-columns:24px minmax(0,1fr);column-gap:12px;row-gap:2px;padding:14px 8px;min-height:0}
.sg-work-board.sg-task-compact .sg-work-item-head{grid-column:2;display:flex;flex-wrap:nowrap;justify-content:space-between;align-items:center;gap:8px;font-size:12px;margin:0}
.sg-work-board.sg-task-compact .sg-work-kind{font-size:12px;font-weight:400;min-width:0;overflow-wrap:anywhere}
.sg-work-board.sg-task-compact .sg-work-item-foot{flex:0 1 auto;font-size:12px;white-space:normal;text-align:right;min-width:0;max-width:65%;margin:0;overflow-wrap:anywhere}
.sg-work-board.sg-task-compact .sg-work-item-foot time{display:block;max-width:100%}
.sg-work-board.sg-task-compact .sg-work-item-main{display:block;min-width:0;margin:0}
.sg-work-board.sg-task-compact .sg-work-item-main b{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;font-weight:600;font-size:15px;line-height:1.4;margin:2px 0 3px}
.sg-work-board.sg-task-compact .sg-work-summary{display:block;font-size:13px;line-height:1.4;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sg-work-board.sg-task-compact .sg-work-review .sg-work-summary{color:var(--s-warning,#b97309)}
.sg-work-board.sg-task-compact .sg-work-error .sg-work-summary{color:var(--s-danger,#d23a4a)}
.sg-work-board.sg-task-compact .sg-work-running .sg-work-summary{color:var(--s-accent,#2f6df6)}
.sg-work-board.sg-task-compact .sg-task-a11y-status{position:absolute!important;inset:0 auto auto 0;width:1px!important;height:1px!important;min-height:0!important;padding:0!important;margin:0!important;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.sg-work-board.sg-task-compact .sg-work-item-foot time{font-size:12px}
.sg-work-board.sg-task-compact .sg-task-filter-panel h3{color:var(--s-text,#0e1a30)}
.sg-work-board.sg-task-compact .sg-work-toolbar .btn,
.sg-work-board.sg-task-compact .sg-task-filter-actions .btn.primary{background:var(--s-accent-press,#2f6df6);color:var(--s-accent-ink,#fff)}
html[data-theme="dark"] .sg-work-board.sg-task-compact{--s-accent-ink:#0b1424}
html[data-theme="dark"] .sg-work-board.sg-task-compact .sg-work-toolbar .btn,
html[data-theme="dark"] .sg-work-board.sg-task-compact .sg-task-option input:checked+span,
html[data-theme="dark"] .sg-work-board.sg-task-compact .sg-task-filter-actions .btn.primary{background:var(--s-accent,#7aabff)}

.sg-work-board.sg-task-compact .sg-work-icon-running svg{animation:sg-task-spin 1.1s linear infinite}
@keyframes sg-task-spin{to{transform:rotate(360deg)}}
@media(prefers-reduced-motion:reduce){.sg-work-board.sg-task-compact .sg-work-icon-running svg{animation:none}}


/* Tasks HTML reference: preserve visual dimensions instead of increasing
   button size to enlarge the touch target. All selectors are route scoped. */
.sg-work-board.sg-task-compact{ -webkit-text-size-adjust:100%;text-size-adjust:100%;font:15px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.sg-work-board.sg-task-compact .sg-work-toolbar h1{font:700 26px/1.2 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:-.025em}
.sg-work-board.sg-task-compact .sg-work-toolbar .btn{font:600 15px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;gap:6px}
.sg-work-board.sg-task-compact .sg-task-search-field{padding:0 12px;gap:8px}
.sg-work-board.sg-task-compact .sg-task-search-icon{width:20px;position:relative;flex:0 0 20px}
.sg-work-board.sg-task-compact .sg-task-search-icon::before{content:"";position:absolute;inset:0 -12px}
.sg-work-board.sg-task-compact .sg-task-search-field input[type=search]{padding:0;letter-spacing:normal}
.sg-work-board.sg-task-compact .sg-work-tabs{gap:clamp(8px,3vw,18px)}
.sg-work-board.sg-task-compact .sg-work-tabs a{gap:4px;font:600 14px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:normal}
.sg-work-board.sg-task-compact .sg-work-tabs .sg-work-tab-count{font:600 12px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.sg-work-board.sg-task-compact .sg-work-item{padding:14px 8px;column-gap:12px;row-gap:0}
.sg-work-board.sg-task-compact .sg-work-kind,.sg-work-board.sg-task-compact .sg-work-item-foot time{font:400 12px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:normal}
.sg-work-board.sg-task-compact .sg-work-item-main b{font:600 15px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:normal}
.sg-work-board.sg-task-compact .sg-work-summary{font:400 13px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:normal}
.sg-work-board.sg-task-compact .sg-work-update{position:relative;width:max-content;max-width:100%;margin:8px auto;min-height:40px;padding:0 16px;border:0;border-radius:20px;background:var(--s-accent-press,#2f6df6);color:var(--s-accent-ink,#fff);font:600 14px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.sg-work-board.sg-task-compact .sg-work-update::before{content:"";position:absolute;inset:-2px 0}
.sg-work-board.sg-task-compact .sg-work-update[hidden]{display:none}
.sg-work-board.sg-task-compact dialog.sg-task-modal{position:fixed;inset:0;width:100%;height:100%;max-width:none;max-height:none;box-sizing:border-box;margin:0;padding:0;border:0;border-radius:0;background:transparent;overflow:hidden;overscroll-behavior:contain;box-shadow:none}
.sg-work-board.sg-task-compact dialog.sg-task-modal:not([open]){display:none}
.sg-work-board.sg-task-compact dialog.sg-task-modal[open]{display:block}
.sg-work-board.sg-task-compact dialog.sg-task-modal::backdrop{background:transparent;overflow:hidden;overscroll-behavior:contain}
.sg-work-board.sg-task-compact .sg-task-filter-backdrop{touch-action:none;overscroll-behavior:contain}
.sg-work-board.sg-task-compact .sg-task-filter-panel{display:flex;flex-direction:column;max-height:85vh;max-height:85dvh;overflow:hidden;padding:0 16px calc(env(safe-area-inset-bottom,0px) + 16px);font:15px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-text-size-adjust:100%;text-size-adjust:100%;letter-spacing:normal;isolation:isolate}
.sg-work-board.sg-task-compact .sg-task-sheet-head{position:relative;flex:none;padding:26px 0 4px;touch-action:pan-x}
.sg-work-board.sg-task-compact .sg-task-filter-close{position:absolute;inset:0 0 auto;display:flex;justify-content:center;align-items:flex-start;height:44px;min-height:44px;padding:10px 0 0;touch-action:pan-x;z-index:1}
.sg-work-board.sg-task-compact .sg-task-filter-close span{display:block;width:40px;height:4px;min-height:0;padding:0;margin:0;background:var(--s-line-2,#dde4f0)}
.sg-work-board.sg-task-compact .sg-task-filter-panel h3{margin:0;font:700 19px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--s-text,#0e1a30);pointer-events:none}
.sg-work-board.sg-task-compact .sg-task-sheet-body{flex:1 1 auto;min-height:0;min-width:0;overflow-y:auto;overscroll-behavior:contain;scrollbar-width:thin;padding:0 0 4px}
.sg-work-board.sg-task-compact .sg-task-filter-group{margin:16px 0 0;padding:0;border:0;min-width:0}
.sg-work-board.sg-task-compact .sg-task-filter-group legend{padding:0;margin:0 0 8px;font:600 13px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:normal}
.sg-work-board.sg-task-compact .sg-task-options{gap:8px;align-items:start}
.sg-work-board.sg-task-compact .sg-task-option{position:relative;flex:0 0 auto;display:inline-flex;min-height:0;min-width:0;max-width:100%;margin:0;padding:0;border:0;background:transparent}
.sg-work-board.sg-task-compact .sg-task-option span{position:relative;display:flex;align-items:center;justify-content:center;box-sizing:border-box;min-width:44px;height:40px;min-height:40px;max-width:100%;padding:0 clamp(10px,3.3vw,14px);border:0;border-radius:12px;font:400 14px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:normal;white-space:nowrap;overflow-wrap:normal}
.sg-work-board.sg-task-compact .sg-task-option span::before{content:"";position:absolute;inset:-2px 0}
.sg-work-board.sg-task-compact .sg-task-option input:checked+span{font-weight:600}
.sg-work-board.sg-task-compact .sg-task-filter-actions{flex:none;gap:8px;margin:14px 0 0}
.sg-work-board.sg-task-compact .sg-task-filter-actions :is(.btn,.sg-task-chip-reset){box-sizing:border-box;height:44px;min-height:44px;padding:0 16px;font:600 15px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;border-radius:12px}
.sg-work-board.sg-task-compact .sg-task-filter-actions .btn{min-width:0}
@media(max-width:380px){
 .sg-work-board.sg-task-compact .sg-task-options{gap:8px}
 .sg-work-board.sg-task-compact .sg-task-option span{padding-inline:10px}
 .sg-work-board.sg-task-compact .sg-work-tabs{gap:10px}
 .sg-work-board.sg-task-compact .sg-work-tabs a{font-size:13px;gap:3px}
 .sg-work-board.sg-task-compact .sg-task-filter-group{margin-top:12px}
}
/* Keep the four period choices in one row even with wider Android/Linux
   fallback font metrics. At 320px they may wrap without clipping. */
@media(min-width:360px) and (max-width:420px){
 .sg-work-board.sg-task-compact .sg-task-option span{padding-inline:8px}
 .sg-work-board.sg-task-compact .sg-task-filter-group:has(input[name="period"]) .sg-task-options{gap:6px}
 .sg-work-board.sg-task-compact .sg-task-option:has(input[name="period"]) span{padding-inline:5px}
}
@media(max-height:600px){
 .sg-work-board.sg-task-compact .sg-task-filter-panel{max-height:94vh;max-height:94dvh}
 .sg-work-board.sg-task-compact .sg-task-filter-group{margin-top:10px}
}

"""
JS = r"""
(function(){
 const widget=document.querySelector('[data-sg-notifications]');
 if(!widget)return;
 // The same notification dropdown is used by classic Studio and Growth v4.
 // A tap outside closes it without blocking the tap's intended action.
 document.addEventListener('pointerdown',event=>{
   if(widget.open && event.target instanceof Node && !widget.contains(event.target)){
     widget.open=false;
   }
 });
 document.addEventListener('keydown',event=>{
   if(event.key==='Escape' && widget.open){
     const hadFocus=widget.contains(document.activeElement);
     widget.open=false;
     if(hadFocus)widget.querySelector('summary')?.focus();
   }
 });
 const endpoint=widget.getAttribute('data-feed-url');
 const count=widget.querySelector('[data-sg-count]');
 const list=widget.querySelector('[data-sg-notify-list]');
 const detail=document.querySelector('[data-sg-task]');
 const showWork=document.querySelector('[data-sg-work-overview]');
 const workList=document.querySelector('.sg-work-list');
 const workBoard=document.querySelector('[data-sg-work-board]');
 const updateButton=workBoard?.querySelector('[data-sg-work-update]');
 const filters=workBoard?.querySelector('.sg-task-filters');
 if(filters){
   const trigger=filters.querySelector('summary');
   const closeButton=filters.querySelector('.sg-task-filter-close');
   const tabInput=workBoard.querySelector('input[name="tab"]');
   const originalTab=tabInput?.value;
   const radios=Array.from(filters.querySelectorAll('input[type="radio"]'));
   const sheet=filters.querySelector('.sg-task-filter-panel');
   const backdrop=filters.querySelector('.sg-task-filter-backdrop');
   // The disclosure remains usable without JavaScript. Enhance it to a
   // native modal in modern browsers (top layer, inert background, focus).
   let modal=null;
   if(sheet&&backdrop&&typeof HTMLDialogElement!=='undefined'&&typeof HTMLDialogElement.prototype.showModal==='function'){
     modal=document.createElement('dialog');
     modal.className='sg-task-modal';
     modal.setAttribute('aria-labelledby','sg-task-filter-title');
     filters.append(modal);
     modal.append(backdrop,sheet);
     sheet.removeAttribute('role');
   }
   const reduce=matchMedia('(prefers-reduced-motion: reduce)');
   let timer=0, frame=0, drag=null, ignoreClick=false, closing=false, sheetHeight=1;
   const height=()=>sheetHeight;
   function measure(){sheetHeight=Math.max(1,sheet.offsetHeight);}
   // Cache geometry outside pointermove and animation frames.
   const observer=typeof ResizeObserver==='function'?new ResizeObserver(measure):null;
   observer?.observe(sheet);
   const curve='cubic-bezier(0.32, 0.72, 0, 1)';
   function restoreFilterDraft(){
     radios.forEach(input=>{input.checked=input.defaultChecked;});
     if(tabInput)tabInput.value=originalTab;
   }
   function clearMotion(){
     clearTimeout(timer);cancelAnimationFrame(frame);timer=frame=0;
   }
   function offset(){
     const transform=getComputedStyle(sheet).transform;
     return transform==='none'?0:new DOMMatrixReadOnly(transform).m42;
   }
   function move(y,duration=0){
     if(!sheet||!backdrop)return;
     // No transition in the track phase; update the element itself.
     sheet.style.transition=duration?'transform '+duration+'ms '+curve:'none';
     backdrop.style.transition=duration?'opacity '+duration+'ms '+curve:'none';
     sheet.style.transform='translate3d(0,'+y+'px,0)';
     backdrop.style.opacity=String(1-Math.max(0,Math.min(1,y/height())));
   }
   // Exact damped oscillator, in seconds and px/s. No Euler integration or
   // layout measurement per frame, and one position drives both surfaces.
   // Slightly underdamped on snap-back; no bounce on button-triggered motion.
   function settle(target,velocity,onDone){
     const start=offset();
     clearMotion();
     move(start);
     if(reduce.matches){move(target);onDone?.();return;}
     const damping=.72, frequency=27;
     const decay=damping*frequency, wd=frequency*Math.sqrt(1-damping*damping);
     const a=start-target, b=(velocity+decay*a)/wd;
     const began=performance.now();
     const tick=now=>{
       const t=Math.max(0,(now-began)/1000);
       const cos=Math.cos(wd*t), sin=Math.sin(wd*t);
       const e=Math.exp(-decay*t);
       const displacement=e*(a*cos+b*sin);
       const speed=e*((-a*wd*sin+b*wd*cos)-decay*(a*cos+b*sin));
       if((Math.abs(displacement)<.5&&Math.abs(speed)<8)||t>=.65){
         frame=0;move(target);onDone?.();return;
       }
       move(target+displacement);
       frame=requestAnimationFrame(tick);
     };
     frame=requestAnimationFrame(tick);
   }
   function finishClose(){
     clearMotion();closing=false;drag=null;restoreFilterDraft();
     if(modal?.open)modal.close();
     filters.open=false;
     document.documentElement.classList.remove('sg-task-sheet-open');
     sheet.style.removeProperty('transform');sheet.style.removeProperty('transition');
     backdrop.style.removeProperty('opacity');backdrop.style.removeProperty('transition');
     trigger?.focus({preventScroll:true});
   }
   function closeFilters(velocity=null){
     if(!filters.open||closing)return;
     const start=offset();
     clearMotion();closing=true;drag=null;
     measure();
     if(reduce.matches){finishClose();return;}
     if(velocity!==null){settle(height()+2,velocity,finishClose);return;}
     move(start);
     sheet.getBoundingClientRect();
     // Button/backdrop/Escape have no spring bounce; use the sheet curve.
     move(height()+2,500);
     timer=setTimeout(finishClose,530);
   }
   function openFilters(){
     clearMotion();closing=false;drag=null;ignoreClick=false;
     filters.open=true;
     if(modal&&!modal.open){trigger?.focus({preventScroll:true});modal.showModal();}
     document.documentElement.classList.add('sg-task-sheet-open');
     closeButton?.focus({preventScroll:true});
     measure();
     move(height()+2);
     // Commit the starting transform before the interruptible CSS transition.
     sheet.getBoundingClientRect();
     frame=requestAnimationFrame(()=>{frame=0;move(0,reduce.matches?0:500);});
   }
   trigger?.addEventListener('click',event=>{
     event.preventDefault();
     if(filters.open)closeFilters();else openFilters();
   });
   modal?.addEventListener('cancel',event=>{event.preventDefault();closeFilters();});
   modal?.addEventListener('close',()=>{
     if(filters.open&&!modal.open)finishClose();
   });
   backdrop?.addEventListener('click',()=>closeFilters());
   filters.addEventListener('change',event=>{
     if(event.target instanceof HTMLInputElement && event.target.name==='state'&&tabInput){
       tabInput.value=event.target.value==='all'?originalTab:'all';
     }
   });
   if(closeButton){
     closeButton.addEventListener('click',event=>{
       if(ignoreClick&&event.detail>0){ignoreClick=false;return;}
       ignoreClick=false;
       closeFilters();
     });
     closeButton.addEventListener('pointerdown',event=>{
       if(!event.isPrimary||event.button!==0||!filters.open)return;
       const start=offset();
       clearMotion();closing=false;
       measure();
       move(start);
       ignoreClick=false;
       drag={id:event.pointerId,x:event.clientX,y:event.clientY,start,
         samples:[{y:event.clientY,t:event.timeStamp}],moved:false};
       closeButton.setPointerCapture?.(event.pointerId);
     });
     closeButton.addEventListener('pointermove',event=>{
       if(!drag||drag.id!==event.pointerId)return;
       const dy=event.clientY-drag.y;
       if(Math.abs(dy)>5)drag.moved=true;
       drag.samples.push({y:event.clientY,t:event.timeStamp});
       while(drag.samples.length>2&&drag.samples[0].t<event.timeStamp-80)drag.samples.shift();
       const y=drag.start+dy, limit=height();
       move(y<0?y*.2:y>limit?limit+(y-limit)*.2:y);
     });
     function release(event,cancelled){
       if(!drag||drag.id!==event.pointerId)return;
       const d=drag;drag=null;
       const y=offset();
       const last=d.samples.at(-1),first=d.samples[0];
       const elapsed=last.t-first.t;
       const velocity=cancelled||event.timeStamp-last.t>100||elapsed<=0?0:
         Math.max(-4000,Math.min(4000,(last.y-first.y)*1000/elapsed));
       ignoreClick=!cancelled&&d.moved;
       if(!cancelled&&d.moved&&velocity>=-500&&
          (y>height()*.4||(y>12&&velocity>500))){
         closeFilters(velocity);
       }else settle(0,velocity);
     }
     closeButton.addEventListener('pointerup',event=>release(event,false));
     closeButton.addEventListener('pointercancel',event=>release(event,true));
     closeButton.addEventListener('lostpointercapture',event=>release(event,true));
   }
   if(!modal){
     document.addEventListener('keydown',event=>{
       if(filters.open&&event.key==='Escape')closeFilters();
     });
   }
   window.addEventListener('pagehide',()=>{
     if(filters.open)finishClose();
   });
 }
 const previewRail=document.querySelector('[data-sg-work-preview]');
 const previewMq=window.matchMedia('(min-width:1081px)');
 const compactBoard=Boolean(workBoard?.classList.contains('sg-task-compact'));
 // Native mobile task navigation preserves the exact list URL, filters and
 // scroll/focus. Store no task content; storage failures fall back to links.
 const returnLink=document.querySelector('.sg-task-return');
 const taskPath=location.pathname;
 const boardRoot=workBoard?taskPath.replace(/\/work$/,''):
   taskPath.replace(/\/(?:tasks|whiteboard)\/[^/]+$/,'');
 const returnKey='servgo.tasks.return:'+boardRoot;
 function loadReturn(){
   try{
     const value=JSON.parse(sessionStorage.getItem(returnKey)||'null');
     if(!value||!Number.isFinite(value.at)||Date.now()-value.at>30*60*1000||value.at>Date.now()||typeof value.url!=='string'||
       typeof value.task!=='string'||!Number.isFinite(value.y))return null;
     const listUrl=new URL(value.url,location.origin),jobUrl=new URL(value.task,location.origin);
     if(listUrl.origin!==location.origin||listUrl.pathname!==boardRoot+'/work'||
       jobUrl.origin!==location.origin||!jobUrl.pathname.startsWith(boardRoot+'/')||
       !/^\/(?:tasks|whiteboard)\/[^/]+$/.test(jobUrl.pathname.slice(boardRoot.length)))return null;
     return value;
   }catch(_){return null;}
 }
 function storeReturn(value){
   try{sessionStorage.setItem(returnKey,JSON.stringify(value));}catch(_){}
 }
 if(compactBoard){
   workBoard.addEventListener('click',event=>{
     if(previewMq.matches||event.defaultPrevented||event.button!==0||
       event.ctrlKey||event.metaKey||event.altKey||event.shiftKey)return;
     const link=event.target instanceof Element?event.target.closest('a.sg-work-item[href]'):null;
     const verified=link&&previewAnchor(link.closest('.sg-resource-widget'));
     if(!verified)return;
     storeReturn({url:location.pathname+location.search,task:verified.url.pathname,
       y:Math.max(0,window.scrollY),at:Date.now(),returning:false});
   });
   window.addEventListener('pageshow',event=>{
     const saved=loadReturn();
     const navigation=performance.getEntriesByType('navigation')[0];
     if(!saved||saved.url!==location.pathname+location.search||
       !(event.persisted||navigation?.type==='back_forward'||saved.returning))return;
     try{sessionStorage.removeItem(returnKey);}catch(_){}
     // Leave native bfcache scroll restoration intact; use explicit restore
     // for normal loads and focus the original task without moving the page.
     requestAnimationFrame(()=>requestAnimationFrame(()=>{
       const link=Array.from(workBoard.querySelectorAll('a.sg-work-item[href]'))
         .find(a=>new URL(a.href,location.origin).pathname===saved.task);
       link?.focus({preventScroll:true});
       if(!event.persisted)window.scrollTo({top:saved.y,behavior:'instant'});
     }));
   });
 }
 if(returnLink){
   const saved=loadReturn();
   if(saved&&saved.task===taskPath){
     returnLink.href=saved.url;
     returnLink.addEventListener('click',event=>{
       if(event.defaultPrevented||event.button!==0||event.ctrlKey||event.metaKey||
         event.altKey||event.shiftKey)return;
       storeReturn({...saved,returning:true});
       if(document.referrer===new URL(saved.url,location.origin).href&&history.length>1){
         event.preventDefault();history.back();
       }
     });
   }
 }
 let selectedPreviewHref='';
 let previewRequest=null;
 let previewVersion=0;
 let pendingBoard=null;
 let lastSignature=null;
 let shown=[];
 const readAll=widget.querySelector('[data-sg-read-all]');
 let ongoing=false;
 function localizeWorkTimes(root){
   const fmt=options=>new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',...options});
   const full=fmt({dateStyle:'short',timeStyle:'short'});
   const day=fmt({year:'numeric',month:'numeric',day:'numeric'});
   const hm=fmt({hour:'2-digit',minute:'2-digit'});
   const short=fmt({day:'numeric',month:'short'});
   const now=new Date();
   root.querySelectorAll('time[datetime]').forEach(el=>{
     const value=new Date(el.getAttribute('datetime'));
     if(!Number.isFinite(value.getTime()))return;
     const exact=full.format(value)+' МСК';
     el.title=exact;
     if(!el.closest('.sg-task-compact')){el.textContent=exact;return;}
     const age=now.getTime()-value.getTime();
     el.textContent=age>=0&&age<3600000?Math.max(1,Math.round(age/60000))+' мин назад':
       day.format(value)===day.format(now)?'Сегодня, '+hm.format(value):
       short.format(value)+', '+hm.format(value);
     el.setAttribute('aria-label',exact);
   });
 }
 // Compact desktop rows select a read-only detail preview; native links
 // remain available without JavaScript, on mobile, or with modifier keys.
 function previewAnchor(node){
   const a=node?.querySelector('a.sg-work-item[href]');
   if(!a)return null;
   const url=new URL(a.getAttribute('href'),window.location.origin);
   const root=window.location.pathname.replace(/\/work$/, '')+'/';
   if(url.origin!==window.location.origin||!url.pathname.startsWith(root)||
      !/^(?:tasks|whiteboard)\/[^/]+$/.test(url.pathname.slice(root.length)))return null;
   return {a,url};
 }
 function resetTaskPreview(){
   selectedPreviewHref='';
   previewVersion++;
   previewRequest?.abort();
   previewRequest=null;
   workBoard?.querySelectorAll('.sg-work-item[aria-current]').forEach(a=>a.removeAttribute('aria-current'));
   const extra=previewRail?.querySelector('.sg-work-preview-extra');
   if(extra){extra.replaceChildren();extra.hidden=true;}
   if(!previewRail)return;
   const hint=previewRail.querySelector('[data-sg-preview-hint]');
   const detail=previewRail.querySelector('[data-sg-preview-detail]');
   if(hint)hint.hidden=false;
   if(detail)detail.hidden=true;
   const announcement=previewRail.querySelector('[data-sg-preview-announcement]');
   if(announcement)announcement.textContent='';
   workBoard?.querySelectorAll('[data-sg-task-peek]').forEach(b=>
     b.setAttribute('aria-pressed','false'));
 }
 function renderPreviewExtra(url){
   const extra=previewRail?.querySelector('.sg-work-preview-extra');
   if(!extra)return;
   previewRequest?.abort();
   const controller=new AbortController();
   previewRequest=controller;
   const version=++previewVersion;
   extra.hidden=false;
   const message=document.createElement('p');
   message.textContent='Загрузка подробностей…';
   extra.replaceChildren(message);
   fetch(url.pathname+url.search,{credentials:'same-origin',cache:'no-store',signal:controller.signal,
     headers:{Accept:'text/html'}}).then(async response=>{
     if(!response.ok||!response.headers.get('content-type')?.includes('text/html'))throw Error('preview');
     const finalUrl=new URL(response.url||url.href,location.origin);
     const companyRoot=location.pathname.replace(/\/work$/, '')+'/';
     if(finalUrl.origin!==location.origin||!finalUrl.pathname.startsWith(companyRoot))throw Error('preview');
     const parsed=new DOMParser().parseFromString(await response.text(),'text/html');
     if(version!==previewVersion||controller.signal.aborted)return;
     // Copy only text and verified same-company links. Never inject server HTML,
     // forms, scripts or paid/destructive controls into a preview.
     const source=parsed.querySelector('[data-sg-task]');
     const output=document.createDocumentFragment();
     const failure=source?.querySelector('.sg-work-failure,.sg-seo-task-error');
     if(failure){
       const p=document.createElement('p');p.className='sg-preview-error';
       p.textContent=failure.textContent.trim();output.append(p);
     }
     const results=source?.querySelector('.sg-work-results');
     if(results){
       const section=document.createElement('section');
       const heading=document.createElement('h4');heading.textContent='Результаты';section.append(heading);
       const ul=document.createElement('ul');
       for(const entry of results.querySelectorAll('a[href]')){
         const target=new URL(entry.getAttribute('href'),finalUrl);
         if(target.origin!==location.origin||!target.pathname.startsWith(companyRoot))continue;
         const li=document.createElement('li'),a=document.createElement('a');
         a.href=target.pathname+target.search;a.textContent=entry.textContent.trim();
         li.append(a);ul.append(li);
       }
       if(ul.childElementCount)section.append(ul);
       else{
         const p=document.createElement('p');p.className='sg-preview-result-empty';
         p.textContent=results.querySelector('p')?.textContent?.trim()||'Подробные результаты доступны в задании.';
         section.append(p);
       }
       output.append(section);
     }
     const steps=source?.querySelector('.sg-work-steps');
     if(steps){
       const disclosure=document.createElement('details'),summary=document.createElement('summary');
       summary.textContent='Ход выполнения';disclosure.append(summary);
       const ul=document.createElement('ul');
       for(const step of steps.querySelectorAll('li')){
         const li=document.createElement('li');
         li.textContent=Array.from(step.children).map(x=>x.textContent.trim()).filter(Boolean).join(' — ')||step.textContent.trim();
         ul.append(li);
       }
       if(ul.childElementCount){disclosure.append(ul);disclosure.open=!results?.querySelector('a[href]');output.append(disclosure);}
     }
     if(!output.childNodes.length){
       message.textContent='Полные сведения доступны на странице задания.';
       extra.replaceChildren(message);
     }else extra.replaceChildren(output);
   }).catch(error=>{
     if(controller.signal.aborted||version!==previewVersion)return;
     previewRequest=null;
     message.textContent='Не удалось загрузить подробности. Выберите задание повторно или откройте его страницу.';
     extra.replaceChildren(message);
   });
 }
 function showTaskPreview(row){
   if(!previewRail||!previewMq.matches)return;
   const verified=previewAnchor(row);
   if(!verified)return;
   const {a,url}=verified;
   const summary=(selector)=>a.querySelector(selector)?.textContent?.trim()||'';
   const values={
     '[data-sg-preview-kind]': summary('.sg-work-kind'),
     '[data-sg-preview-title]': summary('.sg-work-item-main b'),
     '[data-sg-preview-status]': summary('.sg-work-status'),
     '[data-sg-preview-summary]': summary('.sg-work-summary'),
     '[data-sg-preview-date]': summary('.sg-work-item-foot time'),
   };
   for(const [selector,value] of Object.entries(values)){
     const node=previewRail.querySelector(selector);
     if(node)node.textContent=value;
   }
   const link=previewRail.querySelector('[data-sg-preview-link]');
   if(link)link.href=url.pathname+url.search;
   const hint=previewRail.querySelector('[data-sg-preview-hint]');
   const detail=previewRail.querySelector('[data-sg-preview-detail]');
   if(hint)hint.hidden=true;
   if(detail)detail.hidden=false;
   // The live status stays in the accessibility tree even while detail is
   // hidden, so title and status changes are announced after the reveal.
   const announcement=previewRail.querySelector('[data-sg-preview-announcement]');
   if(announcement)announcement.textContent=
     'Выбрано задание: '+values['[data-sg-preview-title]']+
     '. Статус: '+values['[data-sg-preview-status]'];
   const changed=selectedPreviewHref!==a.getAttribute('href');
   selectedPreviewHref=a.getAttribute('href');
   if(compactBoard){
     workBoard.querySelectorAll('.sg-work-item[aria-current]').forEach(link=>link.removeAttribute('aria-current'));
     a.setAttribute('aria-current','true');
     if(changed||!previewRequest)renderPreviewExtra(url);
   }
   workBoard?.querySelectorAll('[data-sg-task-peek]').forEach(b=>{
     const target=previewAnchor(b.closest('.sg-resource-widget'));
     b.setAttribute('aria-pressed',String(
       Boolean(target&&target.a.getAttribute('href')===selectedPreviewHref)));
   });
 }
 function installPreviewButtons(root){
   if(!previewRail||!previewMq.matches||!root||compactBoard)return;
   root.querySelectorAll('.sg-resource-widget[data-sg-resource-widget="task"]').forEach(row=>{
     if(row.querySelector('[data-sg-task-peek]')||!previewAnchor(row))return;
     const button=document.createElement('button');
     button.type='button';
     button.className='sg-task-peek-action';
     button.dataset.sgTaskPeek='';
     button.textContent='Просмотр';
     button.setAttribute('aria-label','Быстрый просмотр справа: '+
       (row.querySelector('.sg-work-item-main b')?.textContent||'Задание'));
     button.setAttribute('aria-controls','sgWorkPreviewDetail');
     button.setAttribute('aria-pressed','false');
     row.classList.add('sg-has-task-peek');
     row.appendChild(button);
   });
 }
 if(workBoard&&previewRail){
   workBoard.addEventListener('click',event=>{
     const button=event.target instanceof Element ?
       event.target.closest('[data-sg-task-peek]'):null;
     if(button&&workBoard.contains(button)){
       showTaskPreview(button.closest('.sg-resource-widget'));
       return;
     }
     const link=event.target instanceof Element?event.target.closest('a.sg-work-item[href]'):null;
     if(compactBoard&&previewMq.matches&&link&&workBoard.contains(link)&&
       !event.defaultPrevented&&event.button===0&&!event.ctrlKey&&!event.metaKey&&!event.shiftKey&&!event.altKey){
       const row=link.closest('.sg-resource-widget');
       if(!previewAnchor(row))return;
       event.preventDefault();
       showTaskPreview(row);
     }
   });
   previewMq.addEventListener('change',()=>{
     if(previewMq.matches)installPreviewButtons(workBoard);
     else if(compactBoard)resetTaskPreview();
   });
   installPreviewButtons(workBoard);
 }
 const anchor=(item)=>{
   const a=document.createElement('a');
   a.className='sg-notify-entry '+(item.kind==='error'?'sg-notify-error':'');
   a.textContent=item.text;
   const url=new URL(item.url,window.location.origin);
   if(url.origin===window.location.origin&&url.pathname.startsWith('/studio/products/'))
     a.href=url.pathname+url.search;
   else a.href=widget.querySelector('.sg-notify-all')?.getAttribute('href')||'/studio';
   return a;
 };
 // Refresh only the server-rendered task cards. Never reload the whole page
 // while someone is reading a long card, scrolling, or using the search field.
 function applyBoard(fresh){
   const previous=workBoard?.querySelector('.sg-work-list');
   const next=fresh?.querySelector('.sg-work-list');
   if(!previous||!next)return;
   const oldY=window.scrollY;
   previous.replaceChildren(...Array.from(next.childNodes));
   localizeWorkTimes(previous);
   installPreviewButtons(previous);
   if(selectedPreviewHref){
     const match=Array.from(previous.querySelectorAll('.sg-work-item[href]'))
       .find(a=>a.getAttribute('href')===selectedPreviewHref);
     if(match){
       if(compactBoard){previewRequest?.abort();previewRequest=null;}
       showTaskPreview(match.closest('.sg-resource-widget'));
     }
     else resetTaskPreview();
   }
   const oldPages=workBoard.querySelector('.sg-work-pagination');
   const newPages=fresh.querySelector('.sg-work-pagination');
   if(oldPages&&newPages)oldPages.replaceWith(newPages);
   else if(oldPages)oldPages.remove();
   else if(newPages)previous.after(newPages);
   const oldCounts=workBoard.querySelectorAll('.sg-work-tab-count');
   const newCounts=fresh.querySelectorAll('.sg-work-tab-count');
   if(oldCounts.length===newCounts.length){
     oldCounts.forEach((node,i)=>{node.textContent=newCounts[i].textContent;});
   }
   workBoard.dataset.sgListSignature=fresh.dataset.sgListSignature;
   pendingBoard=null;
   if(updateButton)updateButton.hidden=true;
   // Keep the reading position stable if row counts or heights changed.
   window.scrollTo({top:oldY,behavior:'instant'});
 }
 async function refreshBoard(){
   const url=workBoard?.dataset.sgRefreshUrl;
   if(!url)return;
   const response=await fetch(url,{cache:'no-store',credentials:'same-origin',
     headers:{'Accept':'application/vnd.servgo.tasks+html'}});
   if(!response.ok || !(response.headers.get('content-type')||'').includes(
       'application/vnd.servgo.tasks+html'))return;
   const documentHtml=new DOMParser().parseFromString(await response.text(),'text/html');
   const fresh=documentHtml.querySelector('[data-sg-work-board]');
   if(!fresh)return;
   if(fresh.dataset.sgListSignature===workBoard.dataset.sgListSignature){
     pendingBoard=null;
     if(updateButton)updateButton.hidden=true;
     return;
   }
   const list=workBoard.querySelector('.sg-work-list');
   const focusInList=Boolean(list?.contains(document.activeElement));
   const focusInPreview=Boolean(previewRail?.contains(document.activeElement));
   const editingFilters=Boolean(filters?.open||workBoard.querySelector('.sg-work-search')?.contains(document.activeElement));
   const readingList=window.scrollY>240&&list?.getBoundingClientRect().top<120;
   if(focusInList||focusInPreview||editingFilters||readingList){
     pendingBoard=fresh;
     if(updateButton)updateButton.hidden=false;
     return;
   }
   applyBoard(fresh);
 }
 if(updateButton)updateButton.addEventListener('click',()=>{
   if(pendingBoard)applyBoard(pendingBoard);
 });
 document.addEventListener('scroll',()=>{
   if(pendingBoard && window.scrollY<=120 &&
       !workList?.contains(document.activeElement)&&!previewRail?.contains(document.activeElement)&&
       !filters?.open&&!workBoard?.querySelector('.sg-work-search')?.contains(document.activeElement))applyBoard(pendingBoard);
 },{passive:true});
 async function poll({includeBoard=true}={}){
   if(document.hidden||ongoing)return;
   ongoing=true;
   try{
     // The fragment endpoint includes the selected page, query, date range
     // and exact status counts. It must not rely on the recent 45-job feed.
     if(workBoard&&includeBoard){
       try{await refreshBoard();}catch(_){/* list refresh failure must not block notifications */}
     }
     const feedUrl=new URL(endpoint,window.location.origin);
     if(workBoard)feedUrl.searchParams.set('scope','notifications');
     if(detail?.dataset.sgTask &&
        /^[0-9a-f-]{36}$/i.test(detail.dataset.sgTask)){
       feedUrl.searchParams.set('task_id',detail.dataset.sgTask);
     }
     const res=await fetch(feedUrl,{cache:'no-store',credentials:'same-origin',
       headers:{'Accept':'application/json'}});
     if(!res.ok||!(res.headers.get('content-type')||'').includes('application/json'))return;
     const data=await res.json();
     const notes=Array.isArray(data.notices)?data.notices:[];
     shown=notes.map(x=>x.id);
     if(readAll)readAll.hidden=!notes.length;
     count.hidden=!notes.length;
     count.textContent=String(notes.length);
     const sig=notes.map(x=>x.id+':'+x.kind).join(',');
     if(sig!==lastSignature){
       list.replaceChildren();
       if(!notes.length){const p=document.createElement('p');
          p.className='sg-notify-empty';p.textContent='Пока нет материалов, требующих решения.';
          list.appendChild(p);}
       for(const item of notes)list.appendChild(anchor(item));
       lastSignature=sig;
     }
     const jobs=Array.isArray(data.jobs)?data.jobs:[];
     if(detail){
       const currentJob=jobs.find(j=>j.id===detail.dataset.sgTask);
       if(currentJob){
         const seoPhase=detail.dataset.sgStageMode==='seo';
         if(seoPhase && currentJob.state===detail.dataset.sgState){
           const updatedStage=currentJob.current_stage||
             'Подготовка поисковых запросов и плана';
           if(updatedStage!==detail.dataset.sgStage){
             const stageNode=detail.querySelector('[data-sg-seo-stage-text]');
             if(stageNode){
               stageNode.textContent=updatedStage;
               detail.dataset.sgStage=updatedStage;
             }
           }
         }
         const stateChanged=currentJob.state!==detail.dataset.sgState;
         const otherStageChanged=!seoPhase && detail.hasAttribute('data-sg-stage') &&
           currentJob.stage_signature!==detail.dataset.sgStage;
         if((stateChanged||otherStageChanged) &&
            document.visibilityState==='visible')location.reload();
       }
     }
     if(showWork&&!workBoard){
       const statuses=jobs.map(j=>j.id+':'+j.state+':'+Boolean(j.needs_decision)+':'+j.result_count+':'+(j.artifacts||[]).map(a=>a.id+':'+a.status).join(',')).join('|');
       const store=showWork;
       if(store.hasAttribute('data-sg-signature')&&store.dataset.sgSignature!==statuses&&
          document.activeElement?.tagName!=='INPUT' &&
          document.activeElement?.tagName!=='TEXTAREA' ){
          location.reload();
       }
       store.dataset.sgSignature=statuses;
     }
   }catch(_){/* intermittent network errors do not mean work has stopped */ }
   finally{ongoing=false;}
 }
 if(readAll)readAll.addEventListener('click',async()=>{
   if(!shown.length)return;
   readAll.disabled=true;
   try{
     const res=await fetch(readAll.dataset.readUrl,{method:'POST',credentials:'same-origin',
       headers:{'Content-Type':'application/json','Accept':'application/json'},body:JSON.stringify({ids:shown})});
     if(res.ok){lastSignature=null;await poll();}
   }finally{readAll.disabled=false;}
 });
 if(workBoard)localizeWorkTimes(workBoard);
 // The initial HTML already contains the current task board. Do not fetch
 // and parse the same full board again during first paint.
 poll({includeBoard:false});
 window.setInterval(poll,20000);
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll()});
})();
"""
