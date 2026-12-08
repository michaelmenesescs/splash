"""The options form: every option of `splash serve`, read from serve's own
parser (launcher.add_serve_parser) and the table the shared ones are declared
in (serve_options.SERVE_OPTIONS), so that the form, `splash serve --help` and
the command line a profile builds cannot drift apart. A value is the text a
command line gives, checked by the option's own parser; a profile keeps the
values that differ from the option's default alone."""

from __future__ import annotations

import argparse
import contextlib
import io
import shlex
from dataclasses import dataclass
from functools import cache

from server import serve_options

from .. import launcher

# The editors, one for each kind of option: a switch (store_true), one of
# its choices, a typed text, a list (append), a path on this Mac, and a
# secret, which is never shown nor put on a command line.
SWITCH = "switch"
CHOICE = "choice"
TEXT = "text"
LIST = "list"
PATH = "path"
SECRET = "secret"
# The metavars of the options that name a file or folder of this Mac, which
# the form picks with a browser: --model-dir, --mmproj, --cache-dir,
# --chat-template-file and --loop-adapter, 5 of them.
PATH_METAVARS = frozenset({"PATH", "FILE", "FOLDER", "DIRECTORY"})


class FieldError(ValueError):
    """A value an option's parser refuses, in its words."""


@dataclass(frozen=True)
class Field:
    """One option of the form."""

    flag: str
    dest: str
    # The key of its help group (serve_options.GROUPS).
    group: str
    kind: str
    # The parsed value serve takes without the option: the table's, not the
    # environment's, which `environment` names.
    default: object
    help: str
    metavar: str | None
    choices: tuple | None
    required: bool
    environment: str | None
    # What a model's family must have for the option to act on it
    # (ServeOption.needs); None for every model.
    needs: str | None
    # The parser of a value, argparse's type; None takes the text as it is.
    parse_value: object

    def parse(self, text):
        """The value `text` gives the option: a list's items each parsed, a
        switch's truth; FieldError where the option's parser refuses it."""
        if self.kind == SWITCH:
            return bool(text)
        if self.kind == LIST:
            return [self._parse_one(item) for item in text]
        return self._parse_one(text)

    def _parse_one(self, text):
        if not isinstance(text, str):
            raise FieldError(f"{self.flag} takes text, not {type(text).__name__}")
        if self.choices is not None and text not in self.choices:
            raise FieldError(f"choose one of {', '.join(self.choices)}")
        if self.parse_value is None:
            return text
        try:
            return self.parse_value(text)
        except (argparse.ArgumentTypeError, ValueError, TypeError) as error:
            # argparse words a ValueError by the parser's name alone.
            raise FieldError(
                str(error) or f"invalid {self.metavar or 'value'}"
            ) from None

    def is_default(self, value):
        """Whether the stored `value` gives the option its default."""
        if self.kind == SWITCH:
            return bool(value) == bool(self.default)
        try:
            return self.parse(value) == self.default
        except FieldError:
            return False

    def default_text(self):
        """The default as a line shows it."""
        if self.kind == SWITCH:
            return "on" if self.default else "off"
        if self.default is None or self.default == []:
            return "default"
        option = OPTIONS.get(self.flag)
        return option.text(self.default) if option else str(self.default)


# The shared options by flag: the environment, needs and secret of each.
OPTIONS = {option.flag: option for option in serve_options.SERVE_OPTIONS}


def serve_parser():
    """serve's parser, as `splash serve` builds it."""
    commands = launcher._Parser(prog="splash").add_subparsers()
    return launcher.add_serve_parser(commands)


def _kind(action, option):
    if action.nargs == 0:
        return SWITCH
    if option is not None and option.secret:
        return SECRET
    if isinstance(action, argparse._AppendAction):
        return LIST
    if action.choices is not None:
        return CHOICE
    if action.metavar in PATH_METAVARS:
        return PATH
    return TEXT


@cache
def fields():
    """Every option of serve's parser but --help, in its help group, the
    groups in GROUPS order: the launcher's own options first in theirs."""
    titles = {title: key for key, title in serve_options.GROUPS}
    by_group = {key: [] for key, _ in serve_options.GROUPS}
    for group in serve_parser()._action_groups:
        key = titles.get(group.title)
        for action in group._group_actions if key else ():
            if not action.option_strings or action.dest == "help":
                continue
            flag = action.option_strings[0]
            option = OPTIONS.get(flag)
            default = option.options.get("default") if option else action.default
            by_group[key].append(
                Field(
                    flag=flag,
                    dest=action.dest,
                    group=key,
                    kind=_kind(action, option),
                    default=default,
                    help=action.help or "",
                    metavar=action.metavar,
                    choices=tuple(action.choices) if action.choices else None,
                    required=action.required,
                    environment=option.environment if option else None,
                    needs=option.needs if option else None,
                    parse_value=action.type,
                )
            )
    return tuple(field for key, _ in serve_options.GROUPS for field in by_group[key])


def field(flag):
    """The field of `flag`; KeyError for an option serve does not take."""
    for each in fields():
        if each.flag == flag:
            return each
    raise KeyError(flag)


def group_title(key):
    return dict(serve_options.GROUPS)[key]


def elided(values):
    """`values`, flag -> stored value, without those that give their
    option its default, in form order."""
    return {
        each.flag: values[each.flag]
        for each in fields()
        if each.flag in values and not each.is_default(values[each.flag])
    }


def command_line(values):
    """The serve arguments and environment of `values`, flag -> stored
    value: each option as --flag=VALUE, which a value that starts with '-'
    cannot break, a switch as its flag, a list as one argument an item, and
    a secret in its environment variable alone, as serve passes it on to
    the server (serve_options.serve_environment)."""
    argv, environment = [], {}
    for each in fields():
        value = values.get(each.flag)
        if value is None or each.is_default(value):
            continue
        if each.kind == SECRET:
            environment[each.environment] = value
        elif each.kind == SWITCH:
            argv.append(each.flag)
        elif each.kind == LIST:
            argv.extend(f"{each.flag}={item}" for item in value)
        else:
            argv.append(f"{each.flag}={value}")
    return argv, environment


def refusal(argv):
    """serve's refusal of the command line `argv`, in the launcher's words,
    or None for one it takes: the checks that involve more than one option
    (serve_options.check_serve_arguments) and the launcher's own. Its usage
    lines, which argparse prints, are kept off the terminal."""
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            launcher.parse_args(["serve", *argv])
        except launcher.ArgumentRefusal as refused:
            return refused.message
        except SystemExit:
            return "serve refused the command line"
    return None


def shown(argv, environment):
    """The command line of `argv` and `environment` as a shell takes it,
    `splash serve` first, each secret's value masked."""
    secrets = "".join(f"{name}=**** " for name in sorted(environment))
    return secrets + shlex.join(["splash", "serve", *argv])
