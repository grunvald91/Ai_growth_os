import importlib.util,pathlib,tempfile,os
root=pathlib.Path(__file__).parent
spec=importlib.util.spec_from_file_location("volume",root/"product-volume-backup.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d)
 for name,data,mode,expected in [("picture.png",b"\x89PNG\r\n\x1a\n",0o600,"data"),("anonymous",b"\xff\xd8\xff",0o600,"data"),("script.py",b"print(1)",0o600,"code"),("run",b"#!/bin/sh",0o700,"executable"),("unknown.blob",b"unknown",0o600,"unknown")]:
  f=p/name;f.write_bytes(data);f.chmod(mode);assert m.scope_entry(f,f.lstat())==expected
 link=p/"link";link.symlink_to(p/"picture.png");assert m.scope_entry(link,link.lstat())=="nonregular"
print("PRODUCT_VOLUME_SCOPE_FIXTURE_PASS")

with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d)
 for name,data,expected in [("json",b'{"value":1}',"json_candidate"),("text",b"hello world","utf8_text"),("elf",b"\x7fELF","suspected_executable"),("script",b"def malicious():","suspected_code"),("model",b"glTF","gltf_binary")]:
  f=p/name;f.write_bytes(data);assert m.opaque_type(f)==expected
print("PRODUCT_OPAQUE_QUARANTINE_FIXTURE_PASS")
