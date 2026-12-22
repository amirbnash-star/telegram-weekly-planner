"""The systemd unit that README step 5 tells people to copy must exist and start bot.py correctly."""
import configparser
import os

HERE = os.path.dirname(os.path.abspath(__file__))
UNIT = os.path.join(HERE, "telegram-planner.service")


def _unit():
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    with open(UNIT) as f:
        cp.read_file(f)
    return cp


def test_readme_copies_a_file_that_exists():
    with open(os.path.join(HERE, "README.md")) as f:
        assert "cp telegram-planner.service" in f.read()
    assert os.path.isfile(UNIT)


def test_runs_bot_from_the_repo_folder_so_data_lands_in_repo_data():
    svc = _unit()["Service"]
    # bot.py uses the relative path "data"; without WorkingDirectory a user service runs in ~
    assert svc["WorkingDirectory"] == "%h/telegram-planner"
    assert svc["ExecStart"] == "%h/telegram-planner/.venv/bin/python bot.py"
    assert os.path.isfile(os.path.join(HERE, "bot.py"))


def test_token_comes_from_a_private_env_file_not_the_unit():
    svc = _unit()["Service"]
    assert svc["EnvironmentFile"] == "%h/.config/telegram-planner/env"
    with open(UNIT) as f:
        assert "BOT_TOKEN=" not in f.read()


def test_restarts_on_crash_but_not_forever():
    cp = _unit()
    assert cp["Service"]["Restart"] == "on-failure"
    assert int(cp["Unit"]["StartLimitBurst"]) > 0
    assert cp["Install"]["WantedBy"] == "default.target"
