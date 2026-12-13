#!/bin/sh
# Optional, fixed fixture only. Does not run any submitted code.
set -eu
cd "$(dirname "$0")"
docker run --rm --network none --read-only --memory 512m --cpus 1 --pids-limit 100 \
  --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m --mount "type=bind,src=$PWD/repro,dst=/fixture,readonly" \
  eclipse-temurin:21-jdk-alpine sh -ec '
    cd /tmp
    if javac -J-XX:ActiveProcessorCount=2 -J-Xmx96m -J-Duser.language=en -d /tmp /fixture/Parser.java 2>fail.log; then exit 1; fi
    grep "cannot find symbol" fail.log
    sed "s/return normalize(title);/return clean(title);/" /fixture/Parser.java > Parser.java
    javac -J-XX:ActiveProcessorCount=2 -J-Xmx96m -d /tmp Parser.java
    echo "PASS: fixture recompiled"
  '
