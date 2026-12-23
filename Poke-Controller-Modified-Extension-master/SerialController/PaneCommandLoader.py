#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Private copies of Command modules for one pane (画面ごとの Commands 再読込).

``CommandLoader.reload`` re-executes the shared ``Commands.PythonCommands.*``
module objects in place (``importlib.reload``).  A Command that is running in
the other pane keeps calling functions whose globals live in those very module
objects, and lazy imports inside it (``from .studio import runtime``) look the
modules up again, so an in-place reload would swap code under a running
Command.  That is why Reload used to be refused while either pane ran one.

This loader gives a pane its own module tree instead: the Command chosen in the
pane is imported again from the source files under a private package name
``_pokecon_pane_<key>_g<generation>`` that mirrors ``Commands``.  Relative
imports inside it (``.studio.runtime``) resolve inside that private package, so
nothing of the main window's modules is executed again or changed, and the main
window's in-place Reload does not touch the pane's copy either.  ``reload()``
starts a new generation; the previous generation stays importable (a thread
left by its last Command may still import lazily), older ones are dropped from
``sys.modules`` and live only as long as something still references them.  Shared base modules (``Commands.PythonCommandBase``,
``Commands.Keys`` ...) are aliased, never duplicated, so ``issubclass`` checks
against the shared base classes keep working.

Limitation: modules a Command imports with an absolute name
(``from Commands.PythonCommands.X import Y``) are the main window's shared
modules.  ``shared_command_modules()`` reports the ones visible in the copy's
module globals; while such a pane Command runs, the main Reload re-executes
only its selected Command and leaves those shared modules alone.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import re
import sys
import threading
import time
import types

SHARED_ROOT = "Commands"
COMMANDS_PACKAGE = "Commands.PythonCommands"
PRIVATE_PREFIX = "_pokecon_pane_"


def _is_command_module(name):
    return name == COMMANDS_PACKAGE or name.startswith(COMMANDS_PACKAGE + ".")


class PaneCommandLoader:
    def __init__(self, key, commands_dir=None):
        self.key = re.sub(r"[^0-9A-Za-z_]", "_", str(key)) or "pane"
        self.commands_dir = os.path.abspath(commands_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "Commands"))
        self.generation = 0
        self.prefix = None
        self.loaded_at = None
        self.modules = {}       # shared module name -> private module (this generation)
        self.last_error = ""
        self._lock = threading.RLock()

    # ------------------------------------------------------------- generations
    def reload(self):
        """Start a new generation: the next ``resolve`` reads the source files again.

        The caller makes sure no Command of this pane is running.  Only the
        private package names of this pane are added to / removed from
        ``sys.modules``; the main window's ``Commands.*`` modules are untouched.
        """
        with self._lock:
            self.generation += 1
            self.prefix = "{}{}_g{}".format(PRIVATE_PREFIX, self.key, self.generation)
            self.modules = {}
            self.last_error = ""
            self.loaded_at = time.time()
            self._install_packages()
            # Keep the previous generation importable: a helper thread left by
            # its last Command may still run a lazy import.  Older ones go.
            if self.generation > 2:
                self._forget("{}{}_g{}".format(PRIVATE_PREFIX, self.key, self.generation - 2))
            importlib.invalidate_caches()
            return self.generation

    def discard(self):
        """Forget every private module of this pane (pane closed)."""
        with self._lock:
            self._forget_all()
            self.prefix = None
            self.modules = {}

    def _forget_all(self):
        prefix = "{}{}_g".format(PRIVATE_PREFIX, self.key)
        for name in list(sys.modules):
            head = name.split(".", 1)[0]
            if head.startswith(prefix) and head[len(prefix):].isdigit():
                sys.modules.pop(name, None)

    def _install_packages(self):
        root = types.ModuleType(self.prefix, "PokeCon pane {} private Commands".format(self.key))
        root.__path__ = []          # never search: siblings are aliases below
        root.__package__ = self.prefix
        sys.modules[self.prefix] = root
        for name, module in list(sys.modules.items()):
            if (module is None or not name.startswith(SHARED_ROOT + ".")
                    or _is_command_module(name)):
                continue
            alias = self.prefix + name[len(SHARED_ROOT):]
            sys.modules[alias] = module
            if "." not in name[len(SHARED_ROOT) + 1:]:
                setattr(root, name[len(SHARED_ROOT) + 1:], module)
        package_name = self.prefix + COMMANDS_PACKAGE[len(SHARED_ROOT):]
        package = types.ModuleType(package_name)
        package.__path__ = [os.path.join(self.commands_dir, COMMANDS_PACKAGE.split(".")[-1])]
        package.__package__ = package_name
        sys.modules[package_name] = package
        setattr(root, COMMANDS_PACKAGE.split(".")[-1], package)

    @staticmethod
    def _forget(prefix):
        for name in [name for name in list(sys.modules)
                     if name == prefix or name.startswith(prefix + ".")]:
            sys.modules.pop(name, None)

    # ----------------------------------------------------------------- lookups
    def private_name(self, module_name):
        if _is_command_module(module_name):
            return self.prefix + module_name[len(SHARED_ROOT):]
        return "{}.__file__.{}".format(self.prefix, module_name)

    def _import(self, module_name, shared_module):
        name = self.private_name(module_name)
        if _is_command_module(module_name):
            return importlib.import_module(name)
        # DevStudio sample commands are loaded by file; copy them the same way.
        path = getattr(shared_module, "__file__", None)
        if not path:
            raise ImportError("{} has no source file to reload".format(module_name))
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load {}".format(path))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
        return module

    def resolve(self, cls):
        """Return this pane's private copy of the Command class ``cls`` (from the main lists).

        The first call of a generation imports the module again from its
        source file; later calls reuse it.  Raises the import error as is.
        """
        with self._lock:
            if self.prefix is None:
                self.reload()
            module_name = cls.__module__
            module = self.modules.get(module_name)
            if module is None:
                try:
                    module = self._import(module_name, sys.modules.get(module_name))
                except BaseException as error:
                    self.last_error = "{}: {}".format(type(error).__name__, error)
                    raise
                self.modules[module_name] = module
            target = module
            for part in cls.__qualname__.split("."):
                target = getattr(target, part, None)
                if target is None:
                    error = AttributeError("{} no longer defines {}".format(module_name, cls.__qualname__))
                    self.last_error = "{}: {}".format(type(error).__name__, error)
                    raise error
            if not isinstance(target, type):
                raise TypeError("{}.{} is not a class".format(module_name, cls.__qualname__))
            bases = [base for base in cls.__mro__[1:] if base.__module__.startswith(SHARED_ROOT + ".")
                     and not _is_command_module(base.__module__)]
            if bases and not issubclass(target, bases[0]):
                raise TypeError("{} does not derive from {} any more".format(cls.__qualname__, bases[0].__name__))
            # CommandLoader decorates NAME / TAGS on the classes it lists; the
            # pane shows the main list, so mirror that decoration.
            target.NAME = cls.NAME
            target.TAGS = list(getattr(cls, "TAGS", []) or [])
            self.last_error = ""
            return target

    def is_private(self, cls):
        prefix = self.prefix
        return bool(prefix) and str(getattr(cls, "__module__", "")).startswith(prefix + ".")

    def shared_command_modules(self):
        """Main-window ``Commands.PythonCommands`` modules referenced from this copy's globals."""
        with self._lock:
            prefix = self.prefix
            if not prefix:
                return []
            shared = set()
            for name, module in list(sys.modules.items()):
                # aliases of the shared base modules are not part of the copy
                if (module is None or not name.startswith(prefix + ".")
                        or not str(getattr(module, "__name__", "")).startswith(prefix + ".")):
                    continue
                for value in list(vars(module).values()):
                    if isinstance(value, types.ModuleType):
                        owner = value.__name__
                    else:
                        owner = getattr(value, "__module__", None)
                        if not isinstance(owner, str):
                            continue
                    if _is_command_module(owner):
                        shared.add(owner)
            return sorted(shared)

    def state(self):
        return {"generation": self.generation, "loaded_at": self.loaded_at,
                "modules": sorted(self.modules), "error": self.last_error}
