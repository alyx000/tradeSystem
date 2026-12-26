PYTHON_BASE ?= python$(shell cat .python-version)
PROJECT_PYTHON := $(CURDIR)/scripts/project-python
COMMANDS_PYTHON ?= $(PROJECT_PYTHON)

.PHONY: help bootstrap bootstrap-python doctor check check-web check-scripts check-agents hooks-install dev dev-api dev-web commands-doc commands-check dashboard-open search-open commands-open plan-open knowledge-open ingest-open teachers-open holdings-open watchlist-open calendar-open industry-open db-init db-sync db-reconcile holdings holdings-refresh watchlist notes-search db-search market-open market-json market-envelope review-open review-prefill pre post regulatory ingest-list ingest-run-post ingest-run-interface ingest-inspect ingest-health ingest-reconcile wechat-teacher-should-run wechat-teacher-doctor wechat-teacher-collect wechat-teacher-show plan-draft plan-show-draft plan-confirm plan-diagnose plan-review knowledge-list knowledge-add-note knowledge-draft-from-asset knowledge-draft-from-teacher-note today-open today-close today-pre today-post today-regulatory today-evening today-watchlist today-obsidian today-ingest-inspect today-ingest-health recommend-daily recommend-daily-dry recommend-weekly recommend-weekly-dry recommend-trace volume-watch-daily volume-watch-daily-dry volume-watch-trend macro-flash macro-flash-dry macro-flash-show macro-flash-doctor morning-brief-daily morning-brief-daily-dry value-watch-daily value-watch-daily-dry value-watch-report new-high-daily new-high-daily-dry new-high-trend new-high-backfill string-yang-daily string-yang-daily-dry pattern-scan-daily pattern-scan-daily-dry research-digest research-digest-dry earnings-digest earnings-digest-dry

help:
	@echo "Available targets:"
	@echo "  make bootstrap     - install deps and repo-local hooks"
	@echo "  make bootstrap-python - 安装和核验项目 Python 环境"
	@echo "  make doctor        - print local toolchain and env status"
	@echo "  make check         - run web + scripts checks"
	@echo "  make check-web     - run web checks only"
	@echo "  make check-scripts - run scripts checks only"
	@echo "  make check-agents  - 只读检查 AI 协作规则及可选的运行目录"
	@echo "  make commands-doc  - regenerate docs/commands.md from Makefile"
	@echo "  make commands-check - verify docs/commands.md is up to date"
	@echo "  make dev           - run api + web dev servers"
	@echo "  make dev-api       - run api dev server only"
	@echo "  make dev-web       - run web dev server only"
	@echo "  make dashboard-open - open dashboard in browser"
	@echo "  make search-open   - open search center in browser"
	@echo "  make commands-open - open the local command index (docs/commands.md)"
	@echo "  make plan-open     - open plan workbench in browser"
	@echo "  make knowledge-open - open knowledge workbench in browser"
	@echo "  make ingest-open   - open ingest workbench in browser"
	@echo "  make teachers-open - open teacher notes page in browser"
	@echo "  make holdings-open - open holdings page in browser"
	@echo "  make watchlist-open - open watchlist page in browser"
	@echo "  make calendar-open - open calendar page in browser"
	@echo "  make industry-open - open industry page in browser"
	@echo "  make db-init       - initialize sqlite and import history"
	@echo "  make db-sync       - retry pending dual writes"
	@echo "  make db-reconcile  - reconcile YAML and DB"
	@echo "  make holdings      - list active holdings"
	@echo "  make holdings-refresh - refresh sqlite holding quotes for a date"
	@echo "  make watchlist     - list watchlist items"
	@echo "  make notes-search  - search teacher notes (requires KEYWORD)"
	@echo "  make db-search     - cross-table db search (requires KEYWORD)"
	@echo "  make market-open   - open market overview in browser"
	@echo "  make market-json   - fetch market summary JSON for a date"
	@echo "  make market-envelope - fetch post-market envelope JSON for a date"
	@echo "  make review-open   - open review workbench in browser"
	@echo "  make review-prefill - fetch review prefill JSON for a date"
	@echo "  make pre           - run pre-market report for today"
	@echo "  make post          - run post-market report for today"
	@echo "  make ingest-list   - list ingest interfaces"
	@echo "  make ingest-run-post - run post_core ingest for today"
	@echo "  make ingest-run-interface - run one ingest interface (requires NAME)"
	@echo "  make ingest-inspect - inspect ingest audit (DATE optional)"
	@echo "  make ingest-health - show recent ingest health summary"
	@echo "  make ingest-reconcile - reconcile stale running ingest records"
	@echo "  make wechat-teacher-should-run - check strict trading-calendar phase gate (PHASE=)"
	@echo "  make wechat-teacher-doctor - verify local WeRSS credentials and exact whitelist"
	@echo "  make wechat-teacher-collect - archive one WeRSS phase (PHASE= INPUT_BY=)"
	@echo "  make wechat-teacher-show - show unrecorded teacher-note candidates (DATE optional)"
	@echo "  make plan-draft    - create today's minimal trade draft"
	@echo "  make plan-show-draft - show today's draft"
	@echo "  make plan-confirm  - confirm draft into plan (requires DRAFT_ID)"
	@echo "  make plan-diagnose - example diagnose command (requires PLAN_ID)"
	@echo "  make plan-review   - review plan outcome (requires PLAN_ID)"
	@echo "  make knowledge-list - list knowledge assets"
	@echo "  make knowledge-add-note - example add-note command"
	@echo "  make knowledge-draft-from-asset - example draft-from-asset command"
	@echo "  make knowledge-draft-from-teacher-note - draft from teacher_notes (NOTE_ID=)"
	@echo "  make today-open    - alias for today's pre-market flow"
	@echo "  make today-close   - alias for today's post-market flow"
	@echo "  make today-pre     - run today's pre-market flow"
	@echo "  make today-post    - run today's post-market flow"
	@echo "  make today-regulatory - run today's regulatory monitor ingest"
	@echo "  make today-evening - run today's evening flow"
	@echo "  make today-watchlist - run today's watchlist flow"
	@echo "  make today-obsidian - export today's obsidian notes"
	@echo "  make today-ingest-inspect - inspect today's ingest runs"
	@echo "  make today-ingest-health - show today's 7-day ingest health summary"
	@echo "  make recommend-daily / recommend-daily-dry  - 行业推荐日报（钉钉推送 / 干跑预览）"
	@echo "  make research-digest / research-digest-dry  - 每日研报速读（A股+美股机构评级 Top3，钉钉 / 干跑）"
	@echo "  make earnings-digest / earnings-digest-dry  - 业绩预告/快报速报（全市场+缺口验证，钉钉 / 干跑）"
	@echo "  make recommend-weekly / recommend-weekly-dry - 行业推荐周报（钉钉推送 / 干跑预览）"
	@echo "  make recommend-trace - 行业推荐日报带 Raindrop 埋点（dry-run，进 Workshop 看 trace）"
	@echo "  make value-watch-daily / value-watch-daily-dry / value-watch-report - 价值投资条件监控（落库+推送 / 干跑 / 只读快照）"
	@echo "  make morning-brief-daily / morning-brief-daily-dry - 盘前早报（落报告+推送 / 干跑）"
	@echo "  make new-high-daily / new-high-daily-dry - 前复权历史新高统计（落库报告 / 干跑）"
	@echo "  make new-high-trend / new-high-backfill - 前复权历史新高趋势读取 / 近5年回填"
	@echo "  make hooks-install - enable repo-local git hooks"

bootstrap-python:
	"$(PYTHON_BASE)" scripts/bootstrap_python.py

bootstrap: bootstrap-python
	cd web && npm install
	$(MAKE) hooks-install
	@echo "Bootstrap complete. Next: make check"

doctor:
	@echo "node:   $$(node --version 2>/dev/null || echo missing)"
	@echo "npm:    $$(npm --version 2>/dev/null || echo missing)"
	@test -f scripts/.env && echo "scripts/.env: present" || echo "scripts/.env: missing"
	@test -f scripts/.env.example && echo "scripts/.env.example: present" || echo "scripts/.env.example: missing"
	@echo "git hooksPath: $$(git config --get core.hooksPath 2>/dev/null || echo unset)"
	@"$(PROJECT_PYTHON)" --require-ready -c 'import sys; print("python:", sys.version.split()[0], sys.executable)' || exit 1
	@"$(PROJECT_PYTHON)" --require-ready scripts/bootstrap_python.py --verify

check:
	bash check.sh

check-web:
	bash check.sh --web

check-scripts:
	bash check.sh --scripts

check-agents:
	@"$(PROJECT_PYTHON)" -I -B scripts/check_agents.py $(if $(AGENT_RUNTIME),--runtime "$(AGENT_RUNTIME)") $(if $(AGENT_AUTOMATIONS_DIR),--automations-dir "$(AGENT_AUTOMATIONS_DIR)")

commands-doc:
	"$(COMMANDS_PYTHON)" scripts/generate_command_index.py

commands-check:
	"$(COMMANDS_PYTHON)" scripts/generate_command_index.py --check

dev:
	bash dev.sh

dev-api:
	cd scripts && "$(PROJECT_PYTHON)" -m uvicorn api.main:app --reload --port 8000

dev-web:
	cd web && npm run dev

dashboard-open:
	open "http://localhost:5173/"

search-open:
	open "http://localhost:5173/search"

commands-open:
	open "docs/commands.md"

plan-open:
	open "http://localhost:5173/plans/$${DATE:-$$(date +%F)}"

knowledge-open:
	open "http://localhost:5173/knowledge"

ingest-open:
	open "http://localhost:5173/ingest"

teachers-open:
	open "http://localhost:5173/teachers"

holdings-open:
	open "http://localhost:5173/holdings"

watchlist-open:
	open "http://localhost:5173/watchlist"

calendar-open:
	open "http://localhost:5173/calendar"

industry-open:
	open "http://localhost:5173/industry"

db-init:
	cd scripts && "$(PROJECT_PYTHON)" main.py db init

db-sync:
	cd scripts && "$(PROJECT_PYTHON)" main.py db sync

db-reconcile:
	cd scripts && "$(PROJECT_PYTHON)" main.py db reconcile

holdings:
	cd scripts && "$(PROJECT_PYTHON)" main.py db holdings-list

holdings-refresh:
	cd scripts && "$(PROJECT_PYTHON)" main.py db holdings-refresh --date "$${DATE:-$$(date +%F)}" --json

watchlist:
	cd scripts && "$(PROJECT_PYTHON)" main.py db watchlist-list

notes-search:
	@test -n "$$KEYWORD" || (echo "Usage: make notes-search KEYWORD=主线 [FROM=YYYY-MM-DD] [TO=YYYY-MM-DD]" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py db query-notes --keyword "$$KEYWORD" $${FROM:+--from "$$FROM"} $${TO:+--to "$$TO"}

db-search:
	@test -n "$$KEYWORD" || (echo "Usage: make db-search KEYWORD=情绪 [FROM=YYYY-MM-DD] [TO=YYYY-MM-DD]" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py db db-search --keyword "$$KEYWORD" $${FROM:+--from "$$FROM"} $${TO:+--to "$$TO"}

market-open:
	open "http://localhost:5173/market/$${DATE:-$$(date +%F)}"

market-json:
	curl -fsS "http://localhost:8000/api/market/$${DATE:-$$(date +%F)}"

market-envelope:
	curl -fsS "http://localhost:8000/api/post-market/$${DATE:-$$(date +%F)}"

review-open:
	open "http://localhost:5173/review/$${DATE:-$$(date +%F)}"

review-prefill:
	curl -fsS "http://localhost:8000/api/review/$${DATE:-$$(date +%F)}/prefill"

pre:
	cd scripts && "$(PROJECT_PYTHON)" main.py pre

post:
	cd scripts && "$(PROJECT_PYTHON)" main.py post

# 行业推荐定时推送（钉钉机器人）
recommend-daily:
	cd scripts && "$(PROJECT_PYTHON)" main.py recommend daily

recommend-daily-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py recommend daily --dry-run

recommend-weekly:
	cd scripts && "$(PROJECT_PYTHON)" main.py recommend weekly

recommend-weekly-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py recommend weekly --dry-run

# 成交额 Top20 板块集中度监控
volume-watch-daily:
	cd scripts && "$(PROJECT_PYTHON)" main.py volume-watch daily --input-by "$${INPUT_BY:-USER}"

volume-watch-daily-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py volume-watch daily --dry-run --input-by "$${INPUT_BY:-USER}"

volume-watch-trend:
	cd scripts && "$(PROJECT_PYTHON)" main.py volume-watch trend

# 宏观快讯速读(金十源:归档+钉钉,只归档不入库)
macro-flash:
	cd scripts && "$(PROJECT_PYTHON)" main.py macro-flash run

macro-flash-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py macro-flash run --dry-run

macro-flash-show:
	cd scripts && "$(PROJECT_PYTHON)" main.py macro-flash show

macro-flash-doctor:
	cd scripts && "$(PROJECT_PYTHON)" main.py macro-flash doctor

morning-brief-daily:
	cd scripts && "$(PROJECT_PYTHON)" main.py morning-brief daily

morning-brief-daily-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py morning-brief daily --dry-run

# 价值投资条件监控(红利回撤/卖出阶梯/稀缺周线,teacher_notes#391)
value-watch-daily:
	cd scripts && "$(PROJECT_PYTHON)" main.py value-watch daily

value-watch-daily-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py value-watch daily --dry-run

value-watch-report:
	cd scripts && "$(PROJECT_PYTHON)" main.py value-watch report

# 前复权历史新高统计
new-high-daily:
	cd scripts && "$(PROJECT_PYTHON)" main.py new-high daily

new-high-daily-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py new-high daily --dry-run

new-high-trend:
	cd scripts && "$(PROJECT_PYTHON)" main.py new-high trend

new-high-backfill:
	cd scripts && "$(PROJECT_PYTHON)" main.py new-high backfill

# 主线板块串阳首阴股票池
string-yang-daily:
	cd scripts && "$(PROJECT_PYTHON)" main.py string-yang daily

string-yang-daily-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py string-yang daily --dry-run

# 形态篇选股形态观察清单（主线板块内四条件共振）
pattern-scan-daily:
	cd scripts && "$(PROJECT_PYTHON)" main.py pattern-scan daily

pattern-scan-daily-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py pattern-scan daily --dry-run

research-digest:
	cd scripts && "$(PROJECT_PYTHON)" main.py research-digest daily

research-digest-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py research-digest daily --dry-run

earnings-digest:
	cd scripts && "$(PROJECT_PYTHON)" main.py earnings-digest daily

earnings-digest-dry:
	cd scripts && "$(PROJECT_PYTHON)" main.py earnings-digest daily --dry-run

# 行业推荐日报 + Raindrop Workshop 埋点（dry-run，不推钉钉/不调 LLM）；用 .venv-raindrop 的 python3.12
recommend-trace:
	cd scripts && RAINDROP_LOCAL_DEBUGGER="http://localhost:5899/v1/" \
		no_proxy="localhost,127.0.0.1,::1" NO_PROXY="localhost,127.0.0.1,::1" \
		../.venv-raindrop/bin/python main.py recommend daily --dry-run

ingest-list:
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest list-interfaces

ingest-run-post:
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest run --stage post_core --date "$$(date +%F)"

ingest-run-interface:
	@test -n "$$NAME" || (echo "Usage: make ingest-run-interface NAME=block_trade [DATE=YYYY-MM-DD]" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest run-interface --name "$$NAME" --date "$${DATE:-$$(date +%F)}" --json

ingest-inspect:
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest inspect --date "$${DATE:-$$(date +%F)}" $${STAGE:+--stage "$$STAGE"} $${INTERFACE:+--interface "$$INTERFACE"} --json

ingest-health:
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest health --date "$${DATE:-$$(date +%F)}" --days "$${DAYS:-7}" --limit "$${LIMIT:-10}" $${STAGE:+--stage "$$STAGE"} --json

ingest-reconcile:
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest reconcile --stale-minutes "$${STALE_MINUTES:-5}" --json

wechat-teacher-should-run:
	@test -n "$$PHASE" || (echo "Usage: make wechat-teacher-should-run PHASE=post-market|pre-trading-eve [DATE=YYYY-MM-DD]" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py wechat-teacher-feed should-run --phase "$$PHASE" --date "$${DATE:-$$(date +%F)}" --json

wechat-teacher-doctor:
	cd scripts && "$(PROJECT_PYTHON)" main.py wechat-teacher-feed doctor --json

wechat-teacher-collect:
	@test -n "$$PHASE" || (echo "Usage: make wechat-teacher-collect PHASE=post-market|pre-trading-eve INPUT_BY=codex_automation [DATE=YYYY-MM-DD] [FORCE=1] [CACHED_ONLY=1] [DRY_RUN=1]" && exit 2)
	@test -n "$$INPUT_BY" || (echo "Usage: make wechat-teacher-collect PHASE=post-market|pre-trading-eve INPUT_BY=codex_automation" && exit 2)
	@set --; \
	case "$${FORCE:-}" in ""|0|false|no) ;; 1|true|yes) set -- "$$@" --force ;; *) echo "FORCE must be 0/1/false/true/no/yes" >&2; exit 2 ;; esac; \
	case "$${CACHED_ONLY:-}" in ""|0|false|no) ;; 1|true|yes) set -- "$$@" --cached-only ;; *) echo "CACHED_ONLY must be 0/1/false/true/no/yes" >&2; exit 2 ;; esac; \
	case "$${DRY_RUN:-}" in ""|0|false|no) ;; 1|true|yes) set -- "$$@" --dry-run ;; *) echo "DRY_RUN must be 0/1/false/true/no/yes" >&2; exit 2 ;; esac; \
	cd scripts; \
	"$(PROJECT_PYTHON)" main.py wechat-teacher-feed collect --phase "$$PHASE" --date "$${DATE:-$$(date +%F)}" --input-by "$$INPUT_BY" "$$@" --json

wechat-teacher-show:
	cd scripts && "$(PROJECT_PYTHON)" main.py wechat-teacher-feed show --date "$${DATE:-$$(date +%F)}" $${PHASE:+--phase "$$PHASE"} --json

plan-draft:
	cd scripts && "$(PROJECT_PYTHON)" main.py plan draft --date "$$(date +%F)"

plan-show-draft:
	cd scripts && "$(PROJECT_PYTHON)" main.py plan show-draft --date "$$(date +%F)"

plan-confirm:
	@test -n "$$DRAFT_ID" || (echo "Usage: make plan-confirm DRAFT_ID=draft_xxx [DATE=YYYY-MM-DD]" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py plan confirm --date "$${DATE:-$$(date +%F)}" --draft-id "$$DRAFT_ID"

plan-diagnose:
	@test -n "$$PLAN_ID" || (echo "Usage: make plan-diagnose PLAN_ID=plan_xxx" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py plan diagnose --date "$${DATE:-$$(date +%F)}" --plan-id "$$PLAN_ID" --json

plan-review:
	@test -n "$$PLAN_ID" || (echo "Usage: make plan-review PLAN_ID=plan_xxx [DATE=YYYY-MM-DD]" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py plan review --date "$${DATE:-$$(date +%F)}" --plan-id "$$PLAN_ID"

knowledge-list:
	cd scripts && "$(PROJECT_PYTHON)" main.py knowledge list

knowledge-add-note:
	cd scripts && "$(PROJECT_PYTHON)" main.py knowledge add-note --title "资讯摘录" --content "机器人回流，关注 002594.SZ"

knowledge-draft-from-asset:
	@test -n "$$ASSET_ID" || (echo "Usage: make knowledge-draft-from-asset ASSET_ID=asset_xxx" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py knowledge draft-from-asset --asset-id "$$ASSET_ID" --date "$$(date +%F)"

knowledge-draft-from-teacher-note:
	@test -n "$$NOTE_ID" || (echo "Usage: make knowledge-draft-from-teacher-note NOTE_ID=42" && exit 2)
	cd scripts && "$(PROJECT_PYTHON)" main.py knowledge draft-from-teacher-note --note-id "$$NOTE_ID" --date "$${DATE:-$$(date +%F)}"

today-open: today-pre

today-close: today-post

today-pre:
	cd scripts && "$(PROJECT_PYTHON)" main.py pre --date "$$(date +%F)"

today-post:
	cd scripts && "$(PROJECT_PYTHON)" main.py post --date "$$(date +%F)"

today-regulatory:
	cd scripts && "$(PROJECT_PYTHON)" main.py regulatory --date "$$(date +%F)"

today-evening:
	cd scripts && "$(PROJECT_PYTHON)" main.py evening --date "$$(date +%F)"

today-watchlist:
	cd scripts && "$(PROJECT_PYTHON)" main.py watchlist --date "$$(date +%F)"

today-obsidian:
	cd scripts && "$(PROJECT_PYTHON)" main.py obsidian --date "$$(date +%F)"

today-ingest-inspect:
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest inspect --date "$$(date +%F)" --json

today-ingest-health:
	cd scripts && "$(PROJECT_PYTHON)" main.py ingest health --date "$$(date +%F)" --days 7 --json

hooks-install:
	git config core.hooksPath .githooks
	chmod +x .githooks/pre-push check.sh scripts/check.sh dev.sh
	@echo "Installed repo-local hooks at .githooks"
