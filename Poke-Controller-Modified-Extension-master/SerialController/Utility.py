#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import importlib
import inspect
import os
from glob import glob
from os.path import join, relpath
from logging import getLogger, DEBUG, NullHandler

logger = getLogger(__name__)
logger.addHandler(NullHandler())
logger.setLevel(DEBUG)
logger.propagate = True


def ospath(path):
    return path.replace("/", os.sep)


# Show all file names under the directory
def browseFileNames(path=".", ext="", recursive=True, name_only=True):
    search_path = join(path, "**") if recursive else path
    search_path = join(search_path, "*" + ext)

    if name_only:
        return [relpath(f, path) for f in glob(search_path, recursive=recursive)]
    else:
        return glob(search_path, recursive=recursive)


def getClassesInModule(module):
    classes = []
    for members in inspect.getmembers(module, inspect.isclass):
        classes.append(members[1])
    return classes


def getModuleNames(base_path):
    filenames = browseFileNames(path=base_path, ext=".py", name_only=False)
    return [name[:-3].replace(os.sep, ".") for name in filenames]


def importAllModules(base_path, mod_names=None, errors=None):
    """Import command modules independently so one broken file is isolated."""
    modules = []
    for name in getModuleNames(base_path) if mod_names is None else mod_names:
        logger.debug(f"Import module: {name}")
        try:
            modules.append(importlib.import_module(name))
        except (Exception, SystemExit) as error:
            # 2026-11-07: import だけで sys.exit するスクリプトが 1 つあると、SystemExit が読み込みのスレッドごと
            # 終わらせ、Commands が「Loading...」のまま空になった。他の失敗と同じくそのファイルだけ除外する。
            logger.exception("Could not import command module: %s", name)
            if errors is not None:
                errors.append({"module": str(name), "error": str(error)})

    return modules
