# herdr-resume：herdr 终端被恢复（herdr-core 停止后重启、WSL 关机、Windows 重启）后，
# 在新 shell 第一次出提示符前续上原来的 agent 会话。由 ~/.zshrc 末尾 source。
# 非交互 shell、非 herdr 终端直接返回；重复 source 无副作用。
[[ -o interactive && -n ${HC_TERMINAL_ID-} ]] || return 0
(( ${+functions[_herdr_resume_precmd]} )) && return 0

typeset -g _herdr_resume_first=1 _herdr_resume_pending= _herdr_resume_skipped=
typeset -g _herdr_resume_up_keymap= _herdr_resume_up_csi= _herdr_resume_up_ss3=
typeset -g _herdr_resume_file="${HERDR_RESUME_STATE:-$HOME/.local/state/herdr-resume}/${HC_SESSION:-default}/${HC_TERMINAL_ID}.json"

# herdr-core 0.1.23+ 原生 OSC 7577 恢复通过 zsh -ic/-lic 包装执行：
# 仅精确匹配官方三种包装串时让渡恢复权并清除旧快照，避免退出 pi 后二次复活，同时不误伤普通 zsh -ic 诊断命令。
case ${ZSH_EXECUTION_STRING-} in
  'exec "$1" __resume "$2" --first'|\
  '"$1" __resume "$2"; exec "$0" -i'|\
  '"$1" __resume "$2"; exec "$0" -li')
    command rm -f -- $_herdr_resume_file
    return 0
    ;;
esac

# 界面语言：与 herdr_resume.py 的 lang() 规则一致
_herdr_resume_zh() {
  local v=${HERDR_RESUME_LANG-}
  if [[ -z $v ]]; then
    v=${LC_ALL:-${LC_MESSAGES:-${LANG-}}}
    [[ -n ${LANGUAGE-} && -n $v && $v != (C|POSIX|C.*) ]] && v=${LANGUAGE%%:*}
  fi
  [[ ${v:l} == zh* ]]
}

_herdr_resume_is_native_up() {
  case "$1" in
    ""|undefined-key|_herdr_resume_up_once|\
    up-line-or-history|up-line-or-search|up-line-or-beginning-search|\
    history-beginning-search-backward|history-search-backward|up-history)
      return 0
      ;;
  esac
  return 1
}

_herdr_resume_bind_target() {
  local out
  out=$(bindkey -M "$1" -- "$2" 2>/dev/null) || return 1
  [[ $out == *' '* ]] || return 1
  REPLY=${out##* }
}

_herdr_resume_disarm_up() {
  [[ -n $_herdr_resume_up_keymap ]] || return 0
  [[ -n $_herdr_resume_up_csi ]] && bindkey -M "$_herdr_resume_up_keymap" -- '^[[A' "$_herdr_resume_up_csi"
  [[ -n $_herdr_resume_up_ss3 ]] && bindkey -M "$_herdr_resume_up_keymap" -- '^[OA' "$_herdr_resume_up_ss3"
  _herdr_resume_skipped=
  _herdr_resume_up_keymap=
  _herdr_resume_up_csi=
  _herdr_resume_up_ss3=
}

_herdr_resume_up_once() {
  local orig=""
  case "$KEYS" in
    $'\e[A') orig=$_herdr_resume_up_csi ;;
    $'\eOA') orig=$_herdr_resume_up_ss3 ;;
  esac
  if [[ -n $_herdr_resume_skipped && -z $BUFFER && -z $PREBUFFER ]]; then
    local cmd=$_herdr_resume_skipped
    _herdr_resume_disarm_up
    BUFFER=$cmd
    CURSOR=${#BUFFER}
    return 0
  fi
  if [[ -n $orig && $orig != _herdr_resume_up_once ]]; then
    zle "$orig"
  fi
}

# 当 ↑ 被 Atuin 等外部历史工具接管时，print -s 写入的原生历史不会出现在对方库里。
# 仅对本次跳过安装一次性 ↑ 包装：下一次空行按 ↑ 把恢复命令填入 BUFFER 供编辑并立刻恢复原绑定，
# 不伪造未执行的外部历史记录；若用户先提交了别的命令，则在下一轮 precmd 自动解除。
_herdr_resume_arm_up() {
  local cmd=$1 km=main csi="" ss3="" REPLY=""
  if _herdr_resume_bind_target "$km" '^[[A' && ! _herdr_resume_is_native_up "$REPLY"; then
    csi=$REPLY
  fi
  if _herdr_resume_bind_target "$km" '^[OA' && ! _herdr_resume_is_native_up "$REPLY"; then
    ss3=$REPLY
  fi
  [[ -n $csi || -n $ss3 ]] || return 0
  _herdr_resume_skipped=$cmd
  _herdr_resume_up_keymap=$km
  _herdr_resume_up_csi=$csi
  _herdr_resume_up_ss3=$ss3
  zle -N _herdr_resume_up_once
  [[ -n $csi ]] && bindkey -M "$km" -- '^[[A' _herdr_resume_up_once
  [[ -n $ss3 ]] && bindkey -M "$km" -- '^[OA' _herdr_resume_up_once
}

_herdr_resume_precmd() {
  if (( ! _herdr_resume_first )); then
    [[ -n $_herdr_resume_up_keymap ]] && _herdr_resume_disarm_up
    # 提示符回来说明本 shell 启动的 agent 已退出：属于本 shell 的条目立即作废，
    # 不等下一轮快照，避免主动退出后马上重启又被拉起。
    [[ -e $_herdr_resume_file && "$(<$_herdr_resume_file)" == *"\"shell_pid\": $$,"* ]] \
      && command rm -f -- $_herdr_resume_file
    return 0
  fi
  _herdr_resume_first=0
  [[ ${HERDR_RESUME_MODE:-auto} != off && -e $_herdr_resume_file ]] || return 0

  local -a r
  # claim 输出 4 段，以 NUL 分隔（目录名含换行也不会错位）
  r=("${(@0)$("${HERDR_RESUME_BIN:-$HOME/.local/bin/herdr-resume}" claim \
      --terminal "$HC_TERMINAL_ID" --shell-pid $$ 2>/dev/null)}")
  (( ${#r} == 4 )) || return 0
  local desc=$r[1] dir=$r[2] cmd=$r[3] how=$r[4] key= zh=0
  _herdr_resume_zh && zh=1
  [[ ${HERDR_RESUME_MODE:-auto} == confirm ]] && how=confirm
  if ! builtin cd -q -- "$dir" 2>/dev/null; then
    if (( zh )); then
      print -u2 -r -- "[herdr-resume] 目录已不存在：$dir"
    else
      print -u2 -r -- "[herdr-resume] Directory no longer exists: $dir"
    fi
    how=confirm
  fi
  # 只有固定前缀走 print -P；desc 来自终端标签等外部文本，必须用 print -r 原样输出，
  # 否则在 PROMPT_SUBST 打开时（oh-my-zsh 默认）其中的 $(...) 会被执行。
  if [[ $how == confirm ]]; then
    print -nP -- '%F{cyan}[herdr-resume]%f '
    if (( zh )); then
      print -r -- "$desc —— 命令已填入，Enter 执行，Ctrl-U 放弃"
    else
      print -r -- "$desc — command is on the command line; press Enter to run it, Ctrl-U to discard"
    fi
    print -z -r -- "$cmd"
    return 0
  fi
  local delay=${HERDR_RESUME_DELAY:-3}
  [[ $delay == <1-60> ]] || delay=3
  print -nP -- '%F{cyan}[herdr-resume]%f '
  if (( zh )); then
    print -nr -- "$desc —— ${delay} 秒后恢复（Enter 立即，n/Esc 跳过）"
  else
    print -nr -- "$desc — resuming in ${delay}s (Enter: now, n/Esc: skip)"
  fi
  read -s -t "$delay" -k 1 key
  print
  if [[ $key == [nN] || $key == $'\e' ]]; then
    command rm -f -- $_herdr_resume_file
    print -s -r -- "$cmd"
    _herdr_resume_arm_up "$cmd"
    if (( zh )); then
      print -r -- "[herdr-resume] 已跳过；恢复命令在历史里（↑）"
    else
      print -r -- "[herdr-resume] Skipped; the resume command is in your history (↑)"
    fi
    return 0
  fi
  _herdr_resume_pending=$cmd
}

# 经 zle 提交，命令像手敲的一样进历史、触发 preexec（标题、herdr 状态）。
_herdr_resume_line_init() {
  [[ -n $_herdr_resume_pending ]] || return 0
  BUFFER=$_herdr_resume_pending
  _herdr_resume_pending=
  zle .accept-line
}

autoload -Uz add-zsh-hook add-zle-hook-widget
add-zsh-hook precmd _herdr_resume_precmd
add-zle-hook-widget line-init _herdr_resume_line_init
