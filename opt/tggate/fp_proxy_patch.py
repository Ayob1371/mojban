#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Add /fp/beacon to front_proxy GATE_EXACT (routes it to the gate on 8095)."""
import shutil, sys

P = "/opt/avang/front_proxy.js"
OLD = 'const GATE_EXACT = new Set(["/api/trial"]);'
NEW = 'const GATE_EXACT = new Set(["/api/trial","/fp/beacon"]);'

s = open(P, encoding="utf-8").read()
if NEW in s:
    print("already patched"); sys.exit(0)
if s.count(OLD) != 1:
    print("ABORT — anchor not unique"); sys.exit(1)
shutil.copy(P, P + ".bak_fp")
open(P, "w", encoding="utf-8").write(s.replace(OLD, NEW, 1))
print("front_proxy.js patched (backup: %s.bak_fp)" % P)
