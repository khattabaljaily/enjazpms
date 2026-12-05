#!/usr/bin/env bash
# start both isolated live servers pointed at the fake AI service (mock_ai.py on 9099)
export KT_AI_URL=http://127.0.0.1:9099/v1/chat/completions KT_AI_KEY=kt-fake-key
nohup /tmp/kt_serve.sh ims 8765 >/dev/null 2>&1 &
nohup /tmp/kt_serve.sh pms 8766 >/dev/null 2>&1 &
