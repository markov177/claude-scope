# Bash completion for claude-scope. The candidates come from `claude-scope __complete`, so they follow the
# tool's own commands, options and data. Needs bash-completion 2.12 or later, which loads this file through the
# link in ~/coding/claude/share/bash-completion/completions/ (the bin folder's sibling).

_claude_scope()
{
    local cur prev words cword comp_args
    _comp_initialize -n =: -- "$@" || return
    mapfile -t COMPREPLY < <("${words[0]/#\~/$HOME}" __complete "${words[@]:1:cword}" 2>/dev/null)
    [[ ${COMPREPLY[0]-} ]] || COMPREPLY=()
    # Without candidates the argument is a folder, or the FILE of apply.
    if [[ ${#COMPREPLY[@]} -eq 0 && $cword -gt 1 ]]; then
        case ${words[1]} in
            apply | conf) compopt -o default ;;
            list | sources | why | check | edit) compopt -o dirnames ;;
        esac
    fi
    return 0
} &&
    complete -F _claude_scope claude-scope
