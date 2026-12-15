#!/bin/bash
systemctl start avang-web
systemctl try-restart-mojban-tls 2>/dev/null || systemctl restart mojban-tls 2>/dev/null || true
