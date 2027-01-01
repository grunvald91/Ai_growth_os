"""Read-only fixed-IP TLS and SMTP handshake. No DATA, no recipient delivery, no DNS changes."""
import concurrent.futures,json,socket,ssl,smtplib,subprocess
IP="155.212.162.47"
HOSTS=(("servgo.ru","/"),("servgo.ru","/booking/"),("www.servgo.ru","/"),("growth.servgo.ru","/"),("promo.servgo.ru","/"),("mail.servgo.ru","/"),("smena.servgo.ru","/"),("tech.servgo.ru","/"),("gid.servgo.ru","/"),("sto.servgo.ru","/"),("grunvald.qzz.io","/"),("yaprotestant.servgo.ru","/"),("servgo.ru","/dating"))
CTX=ssl.create_default_context()
def https(item):
 h,p=item
 try:
  r=subprocess.run(["curl","--noproxy","*","--silent","--show-error","--output","/dev/null","--write-out","%{http_code}","--connect-timeout","7","--max-time","15","--resolve",h+":443:"+IP,"https://"+h+p],capture_output=True,text=True,timeout=20)
  return h+p,{"status":r.stdout.strip(),"tls_verified":r.returncode==0,"curl_exit":r.returncode}
 except Exception as e:return h+p,{"category":type(e).__name__,"tls_verified":False}
def smtp(port,relay=False):
 result={}
 try:
  with smtplib.SMTP(timeout=10) as s:
   code,_=s.connect(IP,port);result["greeting"]=code;s._host="mail.servgo.ru"
   code,_=s.ehlo("migration-probe.invalid");result["ehlo"]=code
   result["starttls_offered"]=s.has_extn("starttls")
   if result["starttls_offered"]:
    code,_=s.starttls(context=CTX);result["starttls_code"]=code;result["tls_verified"]=code==220
    code,_=s.ehlo("migration-probe.invalid");result["post_tls_ehlo"]=code
   if relay and result.get("tls_verified"):
    code,_=s.mail("probe@example.net");result["mail_from_reply"]=code
    if code==250:
     code,_=s.rcpt("probe@example.org");result["external_rcpt_reply"]=code;result["relay_rejected"]=500<=code<600
    else:result["relay_rejected"]=500<=code<600
    s.rset()
   result["no_data_sent"]=True
 except Exception as e:result["category"]=type(e).__name__;result["no_data_sent"]=True
 return str(port),result
def imap():
 try:
  with socket.create_connection((IP,993),timeout=8) as raw:
   with CTX.wrap_socket(raw,server_hostname="mail.servgo.ru") as t:
    t.settimeout(5);g=t.recv(1024)
    return {"tls_verified":True,"greeting_ok":g.startswith(b"* OK")}
 except Exception as e:return {"tls_verified":False,"category":type(e).__name__}
def tcp(p):
 try:
  with socket.create_connection((IP,p),timeout=5):return True
 except OSError:return False
rounds=[]
for workers in (1,12,12):
 with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:rounds.append(dict(ex.map(https,HOSTS)))
m=dict([smtp(25,True)])
expected={"growth.servgo.ru/":"302","sto.servgo.ru/":"401","yaprotestant.servgo.ru/":"410","servgo.ru/dating":"410"}
all_exact=all(v["tls_verified"] and v["status"]==expected.get(k,"200") for row in rounds for k,v in row.items())
print(json.dumps({"old_cached_ip":IP,"fixed_ip":True,"read_only":True,"https_rounds":rounds,"all_expected":all_exact,"smtp":m,"no_mail_data_sent":True},sort_keys=True))
