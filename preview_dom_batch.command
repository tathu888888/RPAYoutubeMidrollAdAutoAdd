#!/bin/bash
cd "$(dirname "$0")" || exit 1
python3 youtube_studio_native_batch.py --list-preview --video-from 6 --video-to 6
read -r -p 'Enterで閉じます...'
