#!/bin/bash
cd "$(dirname "$0")" || exit 1
python3 youtube_studio_native_batch.py --current-editor --method type --input-style dom --slots 0 --max-slots 180 --start-sec 20 --interval 20 --skip-existing --settle-delay 2.5
read -r -p '画面の状態を確認してください。Enterで閉じます...'
