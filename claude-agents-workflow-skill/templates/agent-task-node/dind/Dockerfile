# agent-dind —— AI 自己的 Docker(3A-1)。說明見 dind-wall.sh 檔頭。
# compose 要給:privileged、mem_limit、與 agent 同一份 ./agent-work 掛在 /work(AI 的 `docker run -v /work/...`
# 才指得到同一份檔案)、socket volume 掛在 /var/run/agent-dind、自己的網路(不接 aaf 主網路)。
FROM docker:27-dind
COPY dind-wall.sh /usr/local/bin/dind-wall.sh
RUN chmod 755 /usr/local/bin/dind-wall.sh
ENTRYPOINT ["/usr/local/bin/dind-wall.sh"]
