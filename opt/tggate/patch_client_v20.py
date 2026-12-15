#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Patch client chunk v19 -> v20: silent device-fingerprint for the trial button.

- __fpHdr(): جمع‌آوری سیگنال‌های اثر انگشت (canvas/webgl/صفحه/سخت‌افزار/زمان/زبان)
  → POST /fp/beacon → nonce → هدر X-FPG برای درخواست تست رایگان.
- کل کد در try/catch است؛ اگر هر چیز شکست خورد، بدون هدر ادامه می‌دهد و
  gate پیام «نوسازی کنید» می‌دهد (بدون کرش کردن UI).
سپس ارجاع index.html و manifest از v19 به v20 عوض می‌شود (مثل v18→v19 قبلی).
"""
import shutil, subprocess, sys

CHUNK_DIR = "/opt/avang/.next/static/chunks"
SRC = CHUNK_DIR + "/fcbb729a361c0ad2v19.js"
DST = CHUNK_DIR + "/fcbb729a361c0ad2v20.js"
IDX = "/opt/avang/.next/server/app/index.html"
MAN = "/opt/avang/.next/server/app/page_client-reference-manifest.js"
NODE = "/opt/node20/bin/node"

HELPER = (
    'async function __fpHdr(){try{var S={};'
    'try{var c=document.createElement("canvas");c.width=220;c.height=60;'
    'var g=c.getContext("2d");g.textBaseline="top";g.font="15px \'Arial\'";'
    'g.fillStyle="#f60";g.fillRect(0,0,100,25);'
    'g.fillStyle="#0aa";g.fillText("mojban-fp-fingerprint-v20",2,15);'
    'g.fillStyle="rgba(10,60,200,0.55)";g.fillText("fp::2026::stable",6,38);'
    'S.cv=c.toDataURL().slice(-96);}catch(e){}'
    'try{var w=document.createElement("canvas").getContext("webgl");'
    'if(w){var d=w.getExtension("WEBGL_debug_renderer_info");'
    'S.gl=d?String(w.getParameter(d.UNMASKED_RENDERER_WEBGL)):"";}}catch(e){}'
    'S.sc=screen.width+"x"+screen.height+"x"+screen.colorDepth+"x"+screen.pixelDepth;'
    'S.dpr=String(window.devicePixelRatio||1);'
    'S.hc=String(navigator.hardwareConcurrency||0);'
    'S.dm=String(navigator.deviceMemory||0);'
    'try{S.tz=Intl.DateTimeFormat().resolvedOptions().timeZone||"";}catch(e){}'
    'S.lg=(navigator.languages||[navigator.language||""]).join(",");'
    'S.pf=navigator.platform||"";'
    'S.tp=String(navigator.maxTouchPoints||0);'
    'S.ua=navigator.userAgent;'
    'var r=await fetch("/fp/beacon",{method:"POST",'
    'headers:{"Content-Type":"application/json"},'
    'body:JSON.stringify({v:1,s:S})});'
    'var j=await r.json().catch(function(){return{}});'
    'return j.nonce?{"X-FPG":j.nonce}:{};'
    '}catch(e){return{}}}\n'
)

A_OLD = 'await aK("/api/trial",{method:"POST"})'
A_NEW = 'await aK("/api/trial",{method:"POST",headers:await __fpHdr()})'
B_OLD = 'async function x(){if(!i){'
B_NEW = HELPER + 'async function x(){if(!i){'

data = open(SRC, encoding="utf-8").read()
for name, old in (("A", A_OLD), ("B", B_OLD)):
    n = data.count(old)
    print(f"anchor {name}: {n} occurrence(s)")
    if n != 1:
        print("ABORT — anchor not unique"); sys.exit(1)

patched = data.replace(A_OLD, A_NEW).replace(B_OLD, B_NEW)
assert patched != data and "__fpHdr" in patched
open(DST, "w", encoding="utf-8").write(patched)
print("wrote", DST, len(patched), "bytes")

# syntax check (plain script — CJS parse)
r = subprocess.run([NODE, "--check", DST], capture_output=True, text=True)
print("node --check:", "OK" if r.returncode == 0 else "FAIL\n" + r.stderr[:800])
if r.returncode != 0:
    sys.exit(1)

for path in (IDX, MAN):
    shutil.copy(path, path + ".bak_fp_v19")
    s = open(path, encoding="utf-8").read()
    n = s.count("fcbb729a361c0ad2v19")
    s2 = s.replace("fcbb729a361c0ad2v19", "fcbb729a361c0ad2v20")
    open(path, "w", encoding="utf-8").write(s2)
    print(f"{path}: {n} refs -> v20")
print("PATCH DONE — restart avang-web to serve")
