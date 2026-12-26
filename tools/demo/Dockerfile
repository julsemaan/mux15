# Renders the mux15 demo video: `make demo`.
# "julien" is the laptop running the cockpit, "dev" is the remote host "devbox".
FROM node:22-bookworm-slim AS node

FROM ghcr.io/charmbracelet/vhs:v2.0.1 AS demo
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates fd-find fonts-ipafont-gothic git librsvg2-bin make ncurses-term openssh-client openssh-server \
      python3 python3-pip ripgrep \
    && ln -s /usr/bin/fdfind /usr/local/bin/fd && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/ /usr/local/
RUN npm install -g @earendil-works/pi-coding-agent@1.12.0

COPY pyproject.toml README.md LICENSE /opt/mux15/
COPY tools/*.py /opt/mux15/tools/
COPY mux15 /opt/mux15/mux15
RUN cd /opt/mux15 && python3 tools/fetch_tmux.py && pip install --break-system-packages .
COPY integrations/pi /opt/mux15/integrations/pi

ENV LANG=C.UTF-8 PI_OFFLINE=1
RUN set -eux; \
    printf 'LANG=C.UTF-8\nPI_OFFLINE=1\n' >> /etc/environment; \
    useradd -m -s /bin/bash julien; \
    useradd -m -s /bin/bash dev; \
    install -d -m 700 -o julien -g julien /home/julien/.ssh; \
    install -d -m 700 -o dev -g dev /home/dev/.ssh; \
    su julien -c 'ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519'; \
    install -m 600 -o dev -g dev /home/julien/.ssh/id_ed25519.pub /home/dev/.ssh/authorized_keys; \
    ssh-keygen -A; \
    mkdir -p /run/sshd
COPY <<'CONF' /etc/ssh/ssh_config.d/devbox.conf
Host devbox
  HostName 127.0.0.1
  User dev
  StrictHostKeyChecking no
  UserKnownHostsFile /dev/null
  LogLevel ERROR
CONF

COPY <<'PROJECTS' /tmp/projects.sh
# Shell prompt, pi settings and fake projects. Usage: projects.sh <host> <project>...
set -eu
host=$1; shift
colour=$([ "$host" = laptop ] && echo 36 || echo 35)
# The OSC 2 title keeps the build container's hostname out of the tmux status bar.
echo "PS1='\[\e]2;$host\a\e[1;${colour}m\]\u@$host\[\e[0m\]:\[\e[34m\]\w\[\e[0m\]\$ '" >> ~/.bashrc
mkdir -p ~/.pi/agent
cat > ~/.pi/agent/settings.json <<'JSON'
{
  "quietStartup": true,
  "defaultProvider": "demo",
  "defaultModel": "scripted",
  "defaultProjectTrust": "always"
}
JSON
printf 'set -g extended-keys on\nset -g extended-keys-format csi-u\n' > ~/.tmux.conf  # pi warns without these
git config --global user.name "$(id -un)"
git config --global user.email "$(id -un)@example.com"
git config --global init.defaultBranch main
git config --global core.pager cat
for project; do
  mkdir -p ~/src/$project/src && cd ~/src/$project
  git init -q
  case $project in
  api)
    printf 'class RateLimiter:\n    limit = 100\n    window = 60\n\n    def allow(self, key):\n        return self.store.incr(key, self.window) <= self.limit\n' > src/ratelimit.py
    cat > Makefile <<'MAKE'
load-test:
	@for i in $$(seq 1 300); do echo "[$${i}s] $$((4180 + i * 37 % 90)) req/s   p95 $$((11 + i % 4))ms   429s: $$((i * 3))"; sleep 1; done
MAKE
    ;;
  web)
    cat > Makefile <<'MAKE'
test:
	@for t in auth cart checkout orders search webhooks; do sleep 0.3; printf '\033[32m PASS \033[0m tests/%s.test.ts\n' $$t; done; echo; echo '6 files, 48 tests passed'
migrate:
	@for i in $$(seq 1 300); do echo "orders.currency: $$((i * 1600)) / 480000 rows"; sleep 1; done
MAKE
    printf 'ALTER TABLE orders ADD COLUMN currency text;\n' > src/0042_currency.sql
    ;;
  infra)
    cat > Makefile <<'MAKE'
rollout:
	@for i in $$(seq 1 300); do echo "node-$$((i / 8 + 1)): draining, $$((9 - i % 8)) pods left"; sleep 1; done
MAKE
    printf 'node_pool:\n  size: 12\n  version: "1.33"\n' > src/cluster.yaml
    ;;
  esac
  touch README.md
  git add -A && git commit -qm "chore: initial import"
  if [ $project = web ]; then
    for subject in "feat: add checkout page" "fix: keep cart after login" "perf: cache search results" \
        "feat: store currency on orders"; do
      git commit -q --allow-empty -m "$subject"
    done
  fi
done
PROJECTS
RUN su julien -c 'bash /tmp/projects.sh laptop api' && su dev -c 'bash /tmp/projects.sh devbox web infra'

COPY tools/demo /opt/mux15/tools/demo

FROM demo AS render
RUN /opt/mux15/tools/demo/render.sh

FROM scratch AS out
COPY --from=render /tmp/demo/out/ /
