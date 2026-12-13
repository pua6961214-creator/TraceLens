#!/bin/sh
set -eu
cd "$(dirname "$0")"
if ! docker info >/dev/null 2>&1; then
    if [ "${WSL_DISTRO_NAME:-}" != TraceLensLab ]; then
        echo 'Start your Docker engine first.' >&2
        exit 1
    fi
    nohup setsid dockerd --log-level=warn >/tmp/tracelens-dockerd.log 2>&1 </dev/null &
    i=0
    until docker info >/dev/null 2>&1; do
        sleep 1
        i=$((i+1))
        [ "$i" -lt 40 ] || { tail /tmp/tracelens-dockerd.log; exit 1; }
    done
fi
dc(){ docker compose --env-file cluster.env "$@"; }
case "${1:-status}" in
  start)
    if [ -f ../tools/qwen.gguf ] && [ "${2:-ai}" = ai ]; then
        if [ -f ../tools/review.gguf ] && [ -f ../tools/strong.gguf ] && [ -f ../tools/embed.gguf ]; then
            dc --profile ai --profile council --profile pilot up -d
        elif [ -f ../tools/review.gguf ]; then
            dc --profile ai --profile council up -d
        else
            dc --profile ai up -d
        fi
    else
        dc up -d
    fi
    # An inherited SIGHUP on some WSL builds can close Docker's local port proxies.
    if [ "${WSL_DISTRO_NAME:-}" = TraceLensLab ]; then
        for pair in app-a:8791 app-b:8792 duet:18791 model:18788 review:18789 embed:18790 strong:18793; do
            svc=${pair%:*}
            port=${pair#*:}
            if dc --profile ai --profile council --profile pilot ps --services --status running | grep -qx "$svc" && ! netstat -ltn | grep -q "127.0.0.1:$port "; then
                dc --profile ai --profile council --profile pilot restart "$svc"
            fi
        done
    fi ;;
  stop) dc --profile ai --profile council --profile pilot stop ;;
  status) dc --profile ai --profile council --profile pilot ps ;;
  verify) sh verify-fixture.sh ;;
  *) echo 'start [rules] | status | stop | verify' >&2; exit 2 ;;
esac
