#!/bin/bash
B=/opt/ayob/backup/ayob_backup.tar.gz
T=/opt/ayob/backup/.tmp_bk.tar.gz
tar czf $T /root/.ssh/authorized_keys /etc/systemd/system/xray.service /etc/systemd/system/ayob-sshtunnel.service /opt/ayob/xray/config/config.json 2>/dev/null
[ -s $T ] && mv -f $T $B
