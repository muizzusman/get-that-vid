"""M0.2 smoke tests: the package imports, the CLI works, the window opens."""

import re

import pytest

import getthatvid
from getthatvid.__main__ import main


def test_version_is_pep440_like():
    assert re.fullmatch(r"\d+\.\d+\.\d+(\.dev\d+|a\d+|b\d+|rc\d+)?", getthatvid.__version__)


def test_cli_version_exits_cleanly(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"Get That Vid {getthatvid.__version__}"


def test_cli_version_does_not_import_qt():
    import subprocess
    import sys

    code = (
        "import sys\n"
        "from getthatvid.__main__ import main\n"
        "try:\n"
        "    main(['--version'])\n"
        "except SystemExit:\n"
        "    pass\n"
        "assert 'PySide6' not in sys.modules, 'Qt was imported for --version'\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_main_window_opens(qtbot):
    from getthatvid.app import MainWindow, create_app

    app = create_app()
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    assert window.windowTitle() == "Get That Vid"
    assert app.applicationVersion() == getthatvid.__version__
