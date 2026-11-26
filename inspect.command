#!/bin/bash
cd "$(dirname "$0")" || exit 1
/usr/bin/env python3 youtube_studio_native_batch.py --inspect-editor
