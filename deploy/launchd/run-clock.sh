# 仅由已核实身份的 Bash runner 在根目录引入。业务进程沿用原有参数和退出码。
trade_clock_finish() {
    local rc="$1" ended
    ended=$(/bin/date '+%s') || return 0
    ( umask 077; set -C; printf '%s %s\n' "$ended" "$rc" > "$trade_clock_base.end" ) 2>/dev/null || :
}

trade_clock_begin() {
    local stamp day folder
    [[ "$1" =~ ^[a-z0-9-]+$ && "${XPC_SERVICE_NAME:-}" == "com.alyx.tradesystem.$1" ]] || return 0
    stamp=$(TZ=Asia/Shanghai /bin/date '+%F %s') || return 0
    day="${stamp% *}"
    folder="$PWD/data/runs/schedule/$day"
    [[ ! -L data/runs && ! -L data/runs/schedule && ! -L "$folder" ]] || return 0
    ( umask 077; /bin/mkdir -p "$folder" ) 2>/dev/null || return 0
    trade_clock_base="$folder/$1.${stamp#* }.$$"
    ( umask 077; set -C; printf '%s\n' "$1" > "$trade_clock_base.start" ) 2>/dev/null || return 0
    export TRADE_METER_ID="$day.$1"
    trap 'trade_clock_finish "$?"' EXIT
}
trade_clock_begin "$1" || :
