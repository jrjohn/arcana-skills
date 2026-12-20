#!/bin/sh
# agent-dind —— AI 自己的 Docker(3A-1,2026-12-11)。
#
# 為什麼要它:AI 工作階段大量用 docker(起 rust 容器跑 cargo test、起臨時 PG),多數是正當用途;
# 但以前它拿的是**主機的** docker.sock —— 等於能進任何 aaf-* 容器、讀它們的環境變數、
# 起 --network host 的容器繞過一切。牆內的 AI 改用這一台:它只看得到自己起的容器。
#
# 這支做兩件事:
#   1. 起 dockerd,只聽一個 unix socket(放在與 agent 共用的 volume),socket 的群組是
#      claude-agent(gid 1001)—— agent 裡的 claude-agent 用得到,沒有 TCP。
#   2. dockerd 起來之後,在**這個容器的網路命名空間**加防火牆:
#        - 它裡面的容器往外(FORWARD → DOCKER-USER)
#        - 它自己往外(OUTPUT:dockerd 拉映像、--network host 的容器)
#      目的地是私網 / 主機(host.docker.internal = 192.168.65.254)/ Mac 區網 IP → 一律拒;
#      DNS(53)與公網照通 —— 拉映像、cargo fetch、npm 都要。
#
# 防的是「不小心」,不是「蓄意逃脫」:有人在這台裡開 --privileged --network host 的容器,
# 理論上能改掉這些規則(寫在 PR 的缺口裡)。真上線時 agent 應跑在跟正式環境不同的機器上。
#
# 規則上不去 → 不提供 docker(把 dockerd 停掉、退出)。寧可 AI 這輪沒有 docker,
# 也不要一台「看起來在牆內、其實沒有牆」的 docker。狀態寫在 $SOCK_DIR/wall.json,agent 的 /healthz 會帶出來。
set -u

SOCK_DIR=${DIND_SOCK_DIR:-/var/run/agent-dind}
SOCK=$SOCK_DIR/docker.sock
SOCK_GID=${DIND_SOCK_GID:-1001}
STATUS=$SOCK_DIR/wall.json
# 與 server.py 的 _WALL_PRIVATE 同一份清單(agent_session_wall_selftest.py 比對兩邊)。
PRIV="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 192.168.0.0/16 198.18.0.0/15 224.0.0.0/3"

mkdir -p "$SOCK_DIR"
rm -f "$STATUS"

# 第一個參數是 dockerd → 官方 entrypoint 不會再補預設的 tcp://0.0.0.0:2375。
dockerd-entrypoint.sh dockerd --host="unix://$SOCK" --group="$SOCK_GID" ${DIND_DOCKERD_ARGS:-} &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null' TERM INT

fail() {
  echo "[agent-dind] ✗ $*" >&2
  printf '{"up":false,"reason":"%s"}\n' "$*" > "$STATUS"
  kill -TERM "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
  exit 1
}

i=0
until docker -H "unix://$SOCK" info >/dev/null 2>&1; do
  i=$((i + 1))
  [ "$i" -gt 120 ] && fail "dockerd 120 秒內沒起來"
  kill -0 "$pid" 2>/dev/null || fail "dockerd 自己結束了"
  sleep 1
done

# dockerd 用哪個 iptables 後端就跟它用同一個(官方 entrypoint 依 kernel 選 nft 或 legacy);
# 加錯後端的規則不會生效,而且看起來一切正常。
IPT=iptables
$IPT -S DOCKER-USER >/dev/null 2>&1 || IPT=/usr/local/sbin/.iptables-legacy/iptables
$IPT -S DOCKER-USER >/dev/null 2>&1 || fail "找不到 dockerd 的 DOCKER-USER chain"

uplink() {
  $IPT -N AGENT_DIND_UPLINK 2>/dev/null
  $IPT -F AGENT_DIND_UPLINK || return 1
  $IPT -A AGENT_DIND_UPLINK -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN || return 1
  $IPT -A AGENT_DIND_UPLINK -p udp --dport 53 -j RETURN || return 1
  $IPT -A AGENT_DIND_UPLINK -p tcp --dport 53 -j RETURN || return 1
  for n in $PRIV; do
    $IPT -A AGENT_DIND_UPLINK -d "$n" -j REJECT || return 1
  done
  $IPT -A AGENT_DIND_UPLINK -j RETURN
}

# 往同一台裡的其他容器(docker0 / br-*)不經過上行口,照 dockerd 自己的規則走。
inner_ok() {   # $1 = chain
  $IPT -A "$1" -o lo -j RETURN 2>/dev/null
  $IPT -A "$1" -o docker0 -j RETURN && $IPT -A "$1" -o br-+ -j RETURN
}

uplink || fail "上行規則加不上去"
# 它裡面的容器 → 外面。DOCKER-USER 的內容 dockerd 保證不動,而且排在它自己的規則前面。
$IPT -F DOCKER-USER || fail "清不掉 DOCKER-USER"
inner_ok DOCKER-USER || fail "DOCKER-USER 規則加不上去"
$IPT -A DOCKER-USER -j AGENT_DIND_UPLINK || fail "DOCKER-USER 規則加不上去"
$IPT -A DOCKER-USER -j RETURN
# 它自己 → 外面
$IPT -N AGENT_DIND_OUT 2>/dev/null
$IPT -F AGENT_DIND_OUT || fail "AGENT_DIND_OUT 建不起來"
inner_ok AGENT_DIND_OUT || fail "AGENT_DIND_OUT 規則加不上去"
$IPT -A AGENT_DIND_OUT -j AGENT_DIND_UPLINK || fail "AGENT_DIND_OUT 規則加不上去"
$IPT -C OUTPUT -j AGENT_DIND_OUT 2>/dev/null || $IPT -I OUTPUT 1 -j AGENT_DIND_OUT || fail "OUTPUT 掛不上"

# IPv6:compose 網路預設沒有 IPv6;有的話整個擋掉(公網 v4 夠用),擋不了就不提供 docker。
v6=off
if [ -r /proc/net/if_inet6 ] && awk '$6!="lo" && $1 !~ /^fe80/ {f=1} END {exit !f}' /proc/net/if_inet6; then
  IP6=${IPT%iptables}ip6tables
  for c in DOCKER-USER OUTPUT; do
    $IP6 -I "$c" 1 ! -o lo -m conntrack ! --ctstate ESTABLISHED,RELATED -j REJECT 2>/dev/null \
      || fail "有 IPv6 位址但 ip6tables 規則加不上去"
  done
  v6=blocked
fi

# 讀回來驗:規則數對得上才算立起來(「指令沒報錯」≠「規則在」)。
n=$($IPT -S AGENT_DIND_UPLINK | grep -c -- '-j REJECT')
want=$(echo $PRIV | wc -w)
[ "$n" -eq "$want" ] || fail "讀回的拒絕規則 $n 條,應有 $want 條"
$IPT -S DOCKER-USER | grep -q -- '-j AGENT_DIND_UPLINK' || fail "DOCKER-USER 沒接上上行規則"
$IPT -C OUTPUT -j AGENT_DIND_OUT 2>/dev/null || fail "OUTPUT 沒接上"

backend=nft
case "$IPT" in *legacy*) backend=legacy ;; esac
printf '{"up":true,"backend":"%s","rejects":%s,"ipv6":"%s","since":"%s"}\n' \
  "$backend" "$n" "$v6" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$STATUS"
echo "[agent-dind] ✓ 牆已立起($backend,拒絕 $n 段私網,ipv6=$v6);socket=$SOCK 群組 $SOCK_GID" >&2

wait "$pid"
