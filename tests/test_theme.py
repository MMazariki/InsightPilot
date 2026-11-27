"""Light/dark mode (src/theme.py): the button on every page, the browser
script it sends, and the colours each mode uses."""

import pytest

from src import theme
from test_security import make_app  # noqa: F401  (fixture)


def test_both_modes_define_the_same_colours():
    assert set(theme.LIGHT) == set(theme.DARK)
    assert theme.LIGHT["--ip-surface"] == "#FFFFFF"


def test_css_variables_follow_the_mode(monkeypatch):
    monkeypatch.setattr(theme, "current", lambda: "dark")
    css = theme.css_variables()
    assert css.startswith(":root {") and theme.DARK["--ip-canvas"] in css
    monkeypatch.setattr(theme, "current", lambda: "light")
    assert theme.LIGHT["--ip-canvas"] in theme.css_variables()


def test_read_aloud_button_takes_the_mode_colours(monkeypatch):
    from src import read_aloud

    drawn = []
    monkeypatch.setattr(read_aloud.components, "html", lambda html, height: drawn.append(html))
    monkeypatch.setattr(theme, "current", lambda: "dark")
    read_aloud.read_aloud_button("Net sales were 5 million.", "k")
    assert theme.DARK["--ip-surface"] in drawn[0] and "__BG__" not in drawn[0]


@pytest.mark.parametrize("view", ["chat", "documents", "admin", "access",
                                  "alerts", "evaluation"])
def test_toggle_is_on_every_page(make_app, view):  # noqa: F811
    app = make_app()
    app.session_state.view = view
    app.run()
    assert not app.exception
    assert app.button(key="theme_toggle")


def test_toggle_stores_the_choice_and_reloads(make_app):  # noqa: F811
    app = make_app()
    app.run()
    button = app.button(key="theme_toggle")
    assert "dark mode" in button.help                  # the test browser is light
    button.click().run()
    assert not app.exception
    scripts = [h.proto.body for h in app.get("html") if "stActiveTheme" in h.proto.body]
    assert len(scripts) == 1
    assert '"\\"Dark\\""' in scripts[0] and "location.reload()" in scripts[0]
    assert "theme_switch" not in app.session_state     # sent once
