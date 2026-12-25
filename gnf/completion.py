"""Read-only shell completion. Pass completed words only, never execute a command."""

from __future__ import annotations

import argparse
import shlex
from pathlib import Path

from gnf import cli
from gnf.flows import cli as flows
from gnf.flows.store import list_resources, task_names
from gnf.flows.tasks import next_steps
from gnf.project.context import project_root

# A lone slash cannot be a task name or ID. Let the shell handle file quoting.
SCRIPTS = {
    "bash": r"""_gnf() {
    local item quoted cur=${COMP_WORDS[COMP_CWORD]}
    COMPREPLY=()
    while IFS= read -r item; do
        if [[ $item == / ]]; then
            type compopt &>/dev/null && compopt -o default
        elif [[ $item == "$cur"* ]]; then
            printf -v quoted '%q' "$item"
            COMPREPLY+=("$quoted")
        fi
    done < <(gnf --complete bash "${COMP_WORDS[@]:1:COMP_CWORD-1}")
}
if type compopt &>/dev/null; then
    complete -F _gnf gnf
else
    complete -o default -F _gnf gnf
fi""",
    "zsh": r"""_gnf() {
    local -a args items
    args=("${(@Q)words[2,CURRENT-1]}")
    items=("${(@f)$(gnf --complete zsh "${args[@]}")}")
    if [[ $items[1] == / ]]; then
        _files
    else
        compadd -- "${items[@]}"
    fi
}
compdef _gnf gnf""",
    "fish": r"""function __gnf_complete
    set -l args (commandline -opc)
    set -l items (gnf --complete fish $args[2..-1])
    if test "$items[1]" = /
        __fish_complete_path (commandline -ct)
    else
        printf '%s\n' $items
    end
end
complete -c gnf -f -a '(__gnf_complete)'""",
}


def values(action: argparse.Action, command: str, args: dict[str, str]) -> list[str]:
    if action.choices:
        return list(action.choices)
    if action.type is Path:
        return ["/"]
    root = project_root(optional=True)
    if action.dest == "flow":
        return [f["id"] for f in list_resources(root, "flows") if "error" not in f]
    if action.dest == "id":
        return task_names(root)
    if action.dest in ("event", "round") and "id" in args:
        key = flows.task_key(args["id"])
        kind = "human" if command in ("approve", "reject") else "role"
        ready = [step for step in next_steps(root, key)["ready"] if step["type"] == kind]
        if action.dest == "event":
            return [step["event"] for step in ready]
        if "event" in args:
            ready = [step for step in ready if step["event"] == args["event"]]
        return sorted({str(step["round"]) for step in ready})
    return []


def candidates(words: list[str]) -> list[str]:
    forwarded = cli.flow_args(words)
    parser = cli.build_parser() if forwarded is None else flows.build_parser()
    if forwarded is not None:
        words = forwarded
    commands = next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    if not words:
        return [*commands, *parser._option_string_actions]
    command = words[0]
    if command not in commands:
        return []
    parser = commands[command]
    options = parser._option_string_actions
    positional = iter(a for a in parser._actions if not a.option_strings)
    args = {}
    pending = None
    for word in words[1:]:
        if pending:
            args[pending.dest] = word
            pending = None
        elif word.startswith("-"):
            name, sep, value = word.partition("=")
            action = options.get(name)
            if not action or action.dest in ("help", "version"):
                return []
            if action.nargs != 0 and not sep:
                pending = action
            else:
                args[action.dest] = value
        else:
            action = next(positional, None)
            if not action:
                return []
            args[action.dest] = word
    if pending:
        return values(pending, command, args)
    used = set(args)
    for group in parser._mutually_exclusive_groups:
        if any(a.dest in used for a in group._group_actions):
            used.update(a.dest for a in group._group_actions)
    action = next(positional, None)
    items = values(action, command, args) if action else []
    if items == ["/"]:
        return items
    return items + [name for name, opt in options.items() if opt.dest not in used]


def complete(words: list[str]) -> None:
    if not words or words[0] not in SCRIPTS:
        return
    shell, *words = words
    try:
        # Bash retains shell quoting in COMP_WORDS, including escaped spaces.
        if shell == "bash":
            words = [" ".join(shlex.split(word)) for word in words]
        for item in candidates(words):
            print(item)
    except (OSError, ValueError, KeyError, TypeError):
        # Missing or incomplete project data should not interrupt interactive input.
        return
