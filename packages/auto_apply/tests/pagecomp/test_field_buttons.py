"""Dropdowns drawn as buttons, their value mirrors, and lists of chosen items.

Shapes AA misread on a live form (2026-11-30): a ``<button
aria-haspopup="listbox">`` dropdown was read as a plain button and its hidden
value mirror as a text question; a list of chosen items beside a search box
was read as a question of its own. Each rule is structural (ARIA and HTML
semantics), never a site's name or class.
"""

from __future__ import annotations

from pagecomp import Analyzer, observe_html

LEGEND = "<div><abbr>*</abbr> Indicates a required field</div>"


def _read(body: str):
    an = Analyzer(observe_html(f"<body><form>{LEGEND}{body}"
                               "<button type=button>Save and Continue</button></form></body>",
                               url="https://ats.example/apply"), strict=True)
    return an.value("forms"), an.value("formread")


def _dropdown(fid: str, label: str, value: str, shown: str, mirror: str = "") -> str:
    mirror = mirror or f'<input type="text" class="m" value="{value}">'
    return (f'<div><label for="{fid}">{label}<abbr aria-hidden="true">*</abbr></label>'
            f'<div><button aria-haspopup="listbox" type="button" value="{value}" name="{fid}"'
            f' id="{fid}">{shown}</button>{mirror}</div></div>')


def test_a_listbox_button_with_a_value_is_one_dropdown_question() -> None:
    """TEETH: before, the button was a button ('other') and the mirror input
    was the question, read as text."""
    forms, reading = _read(_dropdown("st", "State", "", "Select One")
                           + _dropdown("co", "Country", "c-us", "United States"))
    kinds = sorted((c.tag, c.type, c.id, c.has_value) for c in forms.controls)
    assert kinds == [("button", "role:combobox", "co", True),
                     ("button", "role:combobox", "st", False)], kinds
    assert sorted(f.label for f in reading.fields) == ["Country*", "State*"]
    assert all(f.required == "REQUIRED" for f in reading.fields)
    assert [b.text for b in forms.buttons] == ["Save and Continue"]


def test_a_listbox_button_without_a_name_or_value_stays_a_button() -> None:
    """GUARD: a language or settings menu is page furniture, not a field."""
    forms, reading = _read('<button aria-haspopup="listbox" type="button" id="menu">Settings</button>'
                           '<label for=n>Name</label><input id=n>')
    assert [c.id for c in forms.controls] == ["n"]
    assert "Settings" in [b.text for b in forms.buttons]


def test_only_a_nameless_matching_mirror_is_skipped() -> None:
    """GUARD: an input with its own id, or a different value, after a
    dropdown button is a real control and stays one."""
    own = '<input type="text" id="other" value="c-us">'
    differs = '<input type="text" value="something else">'
    for mirror in (own, differs):
        forms, _ = _read(_dropdown("co", "Country", "c-us", "United States", mirror))
        assert len(forms.controls) == 2, (mirror, [c.id for c in forms.controls])


CHIPS = ('<div><label for="src">How did you hear?</label><div><div>'
         '<div><input placeholder="Search" aria-describedby="d" id="src" value="">'
         '<div id="d" aria-hidden="true">{desc}</div></div>'
         '<div><ul role="listbox" aria-label="items selected">{items}</ul></div>'
         '</div></div></div>')


def _item(text: str) -> str:
    return f'<li role="presentation"><div role="option"><p>{text}</p></div></li>'


def test_a_chosen_items_list_named_by_the_box_is_the_boxs_answer() -> None:
    """TEETH: before, "items selected" was its own question and the search
    box read as empty."""
    forms, reading = _read(CHIPS.format(desc="2 items selected, Job Board, Referral",
                                        items=_item("Job Board") + _item("Referral")))
    assert [(c.id, c.has_value, c.chosen) for c in forms.controls] == [
        ("src", True, ("Job Board", "Referral"))]
    assert [f.label for f in reading.fields] == ["How did you hear?"]


def test_a_list_the_box_does_not_name_stays_a_question() -> None:
    """GUARD: without the description naming every item there is no link,
    and the list is a question of its own."""
    for desc in ("", "1 item selected, Job Board"):
        forms, _ = _read(CHIPS.format(desc=desc,
                                      items=_item("Job Board") + _item("Referral")))
        assert len(forms.controls) == 2, desc
        assert not forms.controls[0].has_value


def test_a_chosen_items_list_beside_more_controls_is_not_paired() -> None:
    """GUARD: the list and the box must be alone in their common container;
    a third control there means the link is not established structurally."""
    body = CHIPS.format(desc="1 item selected, Job Board", items=_item("Job Board"))
    body = body.replace('<div><ul', '<input id="extra" aria-label="Other"><div><ul', 1)
    forms, _ = _read(body)
    assert len(forms.controls) == 3
