import mwparserfromhell

from mwcomposerfromhell import (
    ArticleResolver,
    Namespace,
    WikicodeToHtmlComposer,
    compose,
)


def _get_composer(templates):
    resolver = ArticleResolver()
    resolver.add_namespace("Template", Namespace(templates))
    return WikicodeToHtmlComposer(resolver=resolver)


def test_simple():
    """Render a simple template."""
    # A simple template that's just a string.
    template = "This is a test"
    templates = {"temp": mwparserfromhell.parse(template)}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == "<p>" + template + "</p>"


def test_with_args():
    """Render a content with a template that has arguments."""
    # Template that uses both a position and keyword argument.
    templates = {"temp": mwparserfromhell.parse('This is a "{{{1}}}" "{{{key}}}"')}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp|foobar|key=value}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a "foobar" "value"</p>'


def test_with_default_args():
    """Render a template where arguments fall back to default values."""
    # Template that uses a position argument and a keyword argument, both with
    # defaults.
    templates = {
        "temp": mwparserfromhell.parse('This is a "{{{1|first}}}" "{{{key|second}}}"')
    }

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a "first" "second"</p>'


def test_with_blank_default_args():
    """Render a template where arguments fall back to blank values."""
    # Template that uses a position argument and a keyword argument, both with
    # blank defaults.
    templates = {"temp": mwparserfromhell.parse('This is a "{{{1|}}}" "{{{key|}}}"')}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a "" ""</p>'


def test_with_replaced_default_arg():
    """A default argument that is another replacement."""
    # Template that uses a position argument and a keyword argument, both with
    # defaults.
    templates = {
        "temp": mwparserfromhell.parse(
            'This is a "{{{1|foo {{{default}}}}}}" "{{{key|foo {{{default}}}}}}"'
        )
    }

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp|default=bar}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a "foo bar" "foo bar"</p>'


def test_without_default_args():
    """Render a template where arguments fall back to their keys."""
    # Template that uses a position argument and a keyword argument, without
    # defaults.
    template = 'This is a "{{{1}}}" "{{{key}}}"'
    templates = {"temp": mwparserfromhell.parse(template)}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == "<p>" + template + "</p>"


def test_complex_name():
    """A template name that gets rendered via a different template."""
    templates = {
        "text": mwparserfromhell.parse("{{{1}}}"),
        "temp": mwparserfromhell.parse("This is a test"),
    }

    # Parse the main content. The name of the template is given by another template
    wikicode = mwparserfromhell.parse("{{t{{text|em}}p}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == "<p>This is a test</p>"


def test_complex_parameter_name():
    """A template name that gets rendered via a different template."""
    templates = {
        "text": mwparserfromhell.parse("{{{1}}}"),
        "temp": mwparserfromhell.parse('This is a "{{{1}}}" "{{{key}}}"'),
    }

    # Parse the main content. The name of the template is given by another template
    wikicode = mwparserfromhell.parse("{{temp|first|k{{text|ey}}=second}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a "first" "second"</p>'


def test_complex_parameter_value():
    """A template name that gets rendered via a different template."""
    templates = {
        "text": mwparserfromhell.parse("{{{1}}}"),
        "temp": mwparserfromhell.parse('This is a "{{{1}}}" "{{{key}}}"'),
    }

    # Parse the main content. The name of the template is given by another template
    wikicode = mwparserfromhell.parse("{{temp|fi{{text|rst}}|key={{text|sec}}ond}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a "first" "second"</p>'


def test_complex_arg():
    """An argument name gets generated in a complex fashion."""
    templates = {
        "text": mwparserfromhell.parse("{{{1}}}"),
        "temp": mwparserfromhell.parse(
            'This is a "{{{ {{text|1}} }}}" "{{{ {{text|key}} }}}"'
        ),
    }

    # Parse the main content. The name of the template is given by another template
    wikicode = mwparserfromhell.parse("{{temp|first|key=second}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a "first" "second"</p>'


def test_spaces():
    """Spaces around a template name should be ignored."""
    # A simple template that's just a string.
    template = "This is a test"
    templates = {"temp": mwparserfromhell.parse(template)}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{ temp }}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == "<p>" + template + "</p>"


def test_spaces_with_parameter():
    """Spaces around keyword parameters should be removed."""
    # Template that uses both a position and keyword argument.
    templates = {"temp": mwparserfromhell.parse('This is a "{{{1}}}" "{{{key}}}"')}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp| foobar | key = value}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == '<p>This is a " foobar " "value"</p>'


def test_capitalization():
    """MediaWiki treats the first character as case-insensitive."""
    # A simple template that's just a string.
    template = "This is a test"
    templates = {"temp": mwparserfromhell.parse(template)}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{Temp}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == "<p>" + template + "</p>"


def test_wikilink():
    """Parameters in Wikilinks should be replaced."""
    templates = {"temp": mwparserfromhell.parse("[[{{{1}}}|See more at {{{1}}}]]")}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp|foobar}}")

    # Render the result.
    composer = _get_composer(templates)
    assert (
        composer.compose(wikicode)
        == '<p><a href="/wiki/Foobar" title="Foobar">See more at foobar</a></p>'
    )


def test_externallink():
    """Parameters in external links should be replaced."""
    templates = {"temp": mwparserfromhell.parse("[https://{{{1}}}.com {{{1}}}]")}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp|foobar}}")

    # Render the result.
    composer = _get_composer(templates)
    assert (
        composer.compose(wikicode) == '<p><a href="https://foobar.com">foobar</a></p>'
    )


def test_unknown():
    """An unknown template gets rendered as is."""
    content = "{{temp}}"
    wikicode = mwparserfromhell.parse(content)

    # Render the result.
    assert compose(wikicode) == "<p>" + content + "</p>"


def test_unknown_duplicate():
    """An unknown template gets rendered as is."""
    content = "{{temp}}{{temp}}"
    wikicode = mwparserfromhell.parse(content)

    # Render the result.
    assert compose(wikicode) == "<p>" + content + "</p>"


def test_unknown_list():
    """A list in a parameter of an unknown template stays in that parameter."""
    content = "{{Navbox\n|list1=\n*[[Article]]\n}}"
    wikicode = mwparserfromhell.parse(content)

    # Render the result.
    assert compose(wikicode) == (
        "<p>{{Navbox\n|list1=\n"
        '<ul><li><a href="/wiki/Article" title="Article">Article</a></li></ul>\n'
        "}}</p>"
    )


def test_unknown_in_list():
    """An unknown template inside of a list gets rendered as is."""
    content = "{{temp\n|foo\n|key=bar\n}}"
    wikicode = mwparserfromhell.parse("* " + content + "\n* baz")

    # Render the result.
    assert compose(wikicode) == "<ul><li> " + content + "</li>\n<li> baz</li></ul>"


def test_unknown_list_in_name():
    """A list item with an equals sign in it is the name of a parameter."""
    content = "{{temp|\n* foo = bar\n}} baz"
    wikicode = mwparserfromhell.parse(content)

    # Render the result.
    assert compose(wikicode) == "<p>" + content + "</p>"


def test_list():
    """Lists in parameters are rendered where the parameter is used."""
    templates = {
        "text": mwparserfromhell.parse("b"),
        "temp": mwparserfromhell.parse("<div>{{{1}}}</div><div>{{{key}}}</div>"),
    }

    # Parse the main content.
    wikicode = mwparserfromhell.parse(
        "{{temp|\n* a\n* {{text}}\n|key=\n# c\n}}\nfoobar"
    )

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == (
        "<div>\n<ul><li> a</li>\n<li> b</li></ul>\n</div>"
        "<div><ol><li> c</li></ol></div>\n<p>foobar</p>"
    )


def test_list_from_template():
    """A list in a parameter can also come from another template."""
    templates = {
        "list": mwparserfromhell.parse("* a\n* b"),
        "temp": mwparserfromhell.parse("<div>{{{1}}}</div>"),
    }

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp|{{list}}}}{{unknown|{{list}}}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == (
        "<div><ul><li> a</li>\n<li> b</li></ul></div>"
        "<p>{{unknown|<ul><li> a</li>\n<li> b</li></ul>}}</p>"
    )


def test_list_in_list():
    """A list in a parameter is separate from the list the template is in."""
    templates = {"temp": mwparserfromhell.parse("<div>{{{1}}}</div>")}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("* foo {{temp|\n* bar\n}}\n* baz")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == (
        "<ul><li> foo <div>\n<ul><li> bar</li></ul>\n</div></li>\n<li> baz</li></ul>"
    )


def test_blank_line_in_list():
    """A blank line in a parameter does not end the list the template is in."""
    templates = {"temp": mwparserfromhell.parse("<div>{{{key}}}</div>")}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("* foo {{temp\n|key=bar\n\n}}\n* baz")

    # Render the result.
    composer = _get_composer(templates)
    assert (
        composer.compose(wikicode)
        == "<ul><li> foo <div>bar</div></li>\n<li> baz</li></ul>"
    )


def test_list_with_text():
    """Text around a list in a parameter does not become a paragraph."""
    templates = {"temp": mwparserfromhell.parse("<div>{{{key}}}</div>")}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp|key= foo\n* bar\n\nbaz}}")

    # Render the result.
    composer = _get_composer(templates)
    assert composer.compose(wikicode) == "<div>foo\n<ul><li> bar\n</li></ul>baz</div>"


def test_list_default_arg():
    """A list can be the default value of an argument."""
    templates = {"temp": mwparserfromhell.parse("<div>{{{1|\n* a\n* b\n}}}</div>")}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("{{temp}}")

    # Render the result.
    composer = _get_composer(templates)
    assert (
        composer.compose(wikicode) == "<div>\n<ul><li> a</li>\n<li> b</li></ul>\n</div>"
    )


def test_table_row():
    """A table row in a parameter is part of the table the template is in."""
    templates = {"temp": mwparserfromhell.parse("{{{1}}}")}

    # Parse the main content.
    wikicode = mwparserfromhell.parse("<table>{{temp|<tr><td>foo</td></tr>}}</table>")

    # Render the result.
    composer = _get_composer(templates)
    assert (
        composer.compose(wikicode)
        == "<table><tbody><tr><td>foo</td></tr></tbody></table>"
    )
