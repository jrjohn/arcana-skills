# agent-task-node — Claude execution node for SonataFlow.
# Built FROM the existing daily-ci-agent image so it inherits the claude CLI,
# gh, git, language toolchains, and (via the mounted claude-home) auth.
# Override BASE_IMAGE to point at your agent image.
ARG BASE_IMAGE=daily-ci-agent:latest
FROM ${BASE_IMAGE}

# do_test dispatches to the playwright runner image via the mounted docker.sock — so add just
# the docker CLI (static aarch64 binary, ~50MB; talks to /var/run/docker.sock, no in-image
# daemon). Chromium / build tooling stay in the runner image, not here.
RUN curl -fsSL https://download.docker.com/linux/static/stable/aarch64/docker-27.5.1.tgz -o /tmp/d.tgz \
    && tar xzf /tmp/d.tgz -C /tmp && install /tmp/docker/docker /usr/local/bin/docker \
    && rm -rf /tmp/d.tgz /tmp/docker

# ...and the compose PLUGIN, because the docker CLI alone does not have it: `docker compose` then
# prints docker's own help text and exits non-zero. That is what the coverage step reads as
# "coverage image build failed", so no lcov is produced, so `_sonar` reports ran=False — and the
# PM never sees a Sonar number. 2026-09-07: measured across every sdlc-code-flow round so far.
# A plugin, not a v1 `docker-compose` binary: the code calls `docker compose` (space).
RUN mkdir -p /usr/local/lib/docker/cli-plugins \
    && curl -fsSL https://github.com/docker/compose/releases/download/v2.32.4/docker-compose-linux-aarch64 \
       -o /usr/local/lib/docker/cli-plugins/docker-compose \
    && chmod +x /usr/local/lib/docker/cli-plugins/docker-compose \
    && docker compose version

# ── 3A-1 牆(2026-12-11):AI 工作階段以 claude-agent 跑,不是 root ─────────────────────
# server.py 本身仍是 root(它要用主機 docker.sock 起 runner / 拋棄式堆疊、要設防火牆);
# 只有它叫起來的 `claude -p` 與 PR 自帶的腳本(scenario-autofill.py、scenario-matrix.py)
# 會經 setpriv 降成 claude-agent(uid 1001,基底映像就有)。AGENT_WALL=1 才啟用,見 server.py「3A-1 牆」。
#
#  - iptables:容器內依 uid 擋 claude-agent 連私網 / 主機 / 主堆疊(要 compose 給 NET_ADMIN)。
#  - claude-sim 群組:autofill 那一支以它為主群組,臨時放行規則只認它,不會順便放行同時在跑的別的 AI 工作階段。
#  - /home/claude-agent:claude-agent 原本的 HOME 是 /root(700,進不去)。
#  - /etc/gitconfig:
#      safe.directory=*  root 與 claude-agent 會輪流碰同一份 checkout,沒有它 git 會以
#                        「dubious ownership」拒絕(誰擁有檔案取決於誰最後寫)。
#      credential helper 從**呼叫者自己的** GH_TOKEN 給 github 帳密。clone 網址因此不再嵌 token
#                        —— 以前 token 寫在每份 checkout 的 .git/config 裡,AI 讀得到。
#                        root(server)有 GH_TOKEN;claude-agent 的環境沒有(白名單),helper 給不出東西。
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends iptables >/dev/null \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/sbin/iptables --version \
    && /usr/sbin/groupadd -f -g 1002 claude-sim \
    && mkdir -p /home/claude-agent && /usr/sbin/usermod -d /home/claude-agent claude-agent \
    && chown claude-agent:claude-agent /home/claude-agent && chmod 700 /home/claude-agent \
    && git config --system safe.directory '*' \
    && git config --system credential.https://github.com.helper \
       '!f() { test "$1" = get && test -n "$GH_TOKEN" && printf "username=x-access-token\npassword=%s\n" "$GH_TOKEN"; }; f'

# server.py only needs python3 (already present in the agent image).
# flow-sim binary (linux) for S3b in-pipeline scenario auto-fill — the agent runs the divergence
# proof itself. Built separately (cargo build --bin flow-sim in a linux rust container) and copied
# in; kept out of git (.gitignore) as a build artifact.
COPY flow-sim /usr/local/bin/flow-sim
RUN chmod +x /usr/local/bin/flow-sim

# Per-product conversation memory. Built WITHOUT --features pg-backend on purpose:
# this binary has no pgsearch/pgsearchd/osearch subcommands compiled in, so it cannot
# reach the shared team PG whatever it is handed. That is the isolation between a
# product's own build history and a person's cross-project archive — structural,
# rather than a rule someone has to keep remembering.
# Rebuild: docker run --rm -v ~/claude-archive/crs:/src -w /src -e CARGO_TARGET_DIR=/t \
#   rust:1-slim-bookworm cargo build --release   (note: no --features pg-backend)
#
# 放在 /usr/local/bin:AI 節點被指示自己跑它查專案記憶,而 claude-agent 進不了 /root(700)。
# /root/bin/crs-sqlite 留一個連結,舊的 PROJECT_MEM_CRS 設定照樣能用(server 會在牆內換成這一份)。
COPY bin/crs-sqlite /usr/local/bin/crs-sqlite
RUN chmod 755 /usr/local/bin/crs-sqlite && mkdir -p /root/bin \
    && ln -sf /usr/local/bin/crs-sqlite /root/bin/crs-sqlite

# AI 用的 `docker`:一次一份考試、只刪自己這一輪的。只有 AI 的 PATH 會先找到它(server.py 的 WALL_AI_BIN)。
COPY bin/docker-guard /opt/ai-bin/docker
RUN chmod 755 /opt/ai-bin/docker

COPY server.py /usr/local/bin/agent-task-node.py
# 畫面關的檢查:uiux_gate.py 由 server.py 匯入,uiux_click.js 與排版規則 uiux_layout.mjs 送進無頭瀏覽器的容器跑。
COPY main_lamp.py exam_guard.py manager_desk.py uiux_gate.py uiux_click.js uiux_layout.mjs /usr/local/bin/

ENV PORT=8090 \
    AGENT_TASK_TIMEOUT=900 \
    # S3b 情境自補。2026-08-04 之前它只存在於**執行中的容器**,repo 裡沒有任何地方
    # 設定它 —— 也就是說重建映像會靜默把它關掉,而症狀是「情境缺格突然開始退回
    # implement」,看起來像流程變笨,不像設定掉了。寫在這裡它才跟著映像走。
    #
    # 開著是安全的:自補的情境必須先被證明會分歧(對著拋棄式引擎跑),證不出來就
    # escalate,而靜態閘照樣擋 —— 它從來不會靜靜放行一個缺口。
    SCENARIO_AUTOFILL=1
EXPOSE 8090

# Run as the same non-root agent user the base image uses for tool caches.
# (claude-home is bind-mounted at /root/.claude by compose; HOME stays /root.)
# claude CLI 跟得上 —— 版本原本被基底映像釘死(2026-08-20 實測落後 52 個版本,
# 而且沒有任何地方會說)。entrypoint 在啟動時升級一次:失敗不擋啟動、版本一定印
# 出來、`CLAUDE_CLI_PIN=1` 可以完全關掉。詳見 entrypoint.sh 檔頭。
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

# Claude CLI 在**建置時**就裝最新版,不再只靠 entrypoint 啟動時升級。
#
# 2026-10-14:模型 claude-opus-5-5[1m] 開始要求 Claude Code ≥ 2.1.280,而基底映像
# (daily-ci-agent,3 個月沒重建)裡是 2.1.185。entrypoint 的啟動升級只給 180 秒、失敗不擋 ——
# 10-13 那次剛好逾時,於是每個 AI 節點都 `API Error: 400 … does not support this model`,
# 進化圈連兩輪死在 IntakeReview(stderr 是空的,錯誤只在 /console 的 jsonl 裡)。
# 映像本身帶著最新版,啟動升級失敗時退回的就不是三個月前的版本。
#
# 放在最後:CLAUDE_CLI_REFRESH 一變,只有這一層重做,前面的層都吃快取。
# 每週重建(本機 ~/bin/aaf-agent-weekly-rebuild.sh)傳日期進來,讓這一層確實重抓。
ARG CLAUDE_CLI_REFRESH=unset
RUN echo "claude cli refresh: ${CLAUDE_CLI_REFRESH}" \
 && npm i -g @anthropic-ai/claude-code@latest --silent \
 && claude --version

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
