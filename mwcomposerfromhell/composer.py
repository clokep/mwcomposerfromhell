import html
import html.entities
import re
from collections.abc import Generator, Iterator

from mwparserfromhell import nodes, wikicode
from mwparserfromhell.nodes import extras
from mwparserfromhell.string_mixin import StringMixIn

from mwcomposerfromhell.namespace import (
    ArticleNotFound,
    ArticleResolver,
    CanonicalTitle,
    MagicWordNotFound,
    ParentContext,
    ParserFunctionNotFound,
)
from mwcomposerfromhell.nodes import Wikilink

# The markup for different lists mapped to the list tag and list item tag.
MARKUP_TO_LIST = {
    # Unordered list.
    "*": ("ul", "li"),
    # Ordered list.
    "#": ("ol", "li"),
    # Definition lists.
    ";": ("dl", "dt"),
    ":": ("dl", "dd"),
}

# Tags which should not automatically be wrapped into a paragraph.
_NO_P_TAGS = {
    # All block-level elements,
    # see https://developer.mozilla.org/en-US/docs/Web/HTML/Block-level_elements
    "address",
    "article",
    "aside",
    "blockquote",
    "details",
    "dialog",
    "dd",
    "div",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hgroup",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "ul",
    # Others from trial and error.
    "center",
    "font",
    "object",
}

# Tags that represent a list or list items.
LIST_TAGS = {"ul", "ol", "li", "dl", "dt", "dd"}

# Tags that close a wiki list item.
LIST_ITEM_CLOSING_TAGS = {"li", "dt", "dd"}

# HTML entities for these characters are left in their named form.
ENTITY_ESCAPE_CHARS = {"<", ">", "&", '"', "'"}

# Table markup.
TABLE_ROWS = {"!-", "|-"}
TABLE_CELLS = {"!", "|"}

# One or more line-breaks, including any spaces at the start of lines.
LINE_BREAK_PATTERN = re.compile(r"(\n(?: *\n)*)")
# Patterns used to strip comments.
LINE_BREAK_SPACES_PATTERN = re.compile(r"\n *")
SPACES_LINE_BREAK_PATTERN = re.compile(r" *\n")
# Link trails are any words followed by a space or new-line.
LINK_TRAIL_PATTERN = re.compile(r"^([a-zA-Z]+)\b")
# Named HTML entities, such as "&nbsp;", that appear in plain text.
NAMED_ENTITY_PATTERN = re.compile(r"&([a-zA-Z][a-zA-Z0-9]*);")


def _normalize_named_entity(name: str) -> str:
    """
    Named entities are normalized to their numeric character reference
    (e.g. "&nbsp;" becomes "&#160;") except for the HTML-escaped characters
    (&amp; &lt; &gt; &quot;) and unknown entities.
    """
    try:
        char = html.entities.html5[name + ";"]
        if char in ENTITY_ESCAPE_CHARS:
            return f"&{name};"
        return f"&#{ord(char)};"
    except KeyError:
        return f"&{name};"


def _escape_section_id(value: str) -> str:
    """
    Generate a section ID for a heading (the "html5" fragment mode).

    Whitespace is replaced with an underscore. Case is preserved.
    """
    return re.sub(r"\s", "_", value)


class UnknownNode(Exception):
    pass


class TemplateLoop(Exception):
    """A template loop was found, bail rendering."""


class HtmlComposingError(Exception):
    pass


class WikiNodeVisitor:
    def visit(
        self,
        node: StringMixIn,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        """
        Calculate the method to call to handle this node, passing along inputs to it.

        :param node: The node to handle.
        :param in_root: Whether this node is a direct descendant of the root Wikicode object.
        :param ignore_whitespace: Whether to skip special whitespace handling.
        :return: The result of handling this node (recursively).
        """
        method_name = "visit_" + node.__class__.__name__

        try:
            method = getattr(self, method_name)
        except AttributeError:
            raise UnknownNode(f"Unknown node type: {node.__class__.__name__}") from None

        return method(node, in_root, ignore_whitespace)  # type: ignore[no-any-return]


class WikicodeToHtmlComposer(WikiNodeVisitor):
    """
    Format HTML from parsed Wikicode.

    Note that this is not currently re-usable.

    See https://en.wikipedia.org/wiki/Help:Wikitext for a full definition.
    """

    def __init__(
        self,
        resolver: ArticleResolver | None = None,
        red_links: bool = False,
        expand_templates: bool = True,
        context: ParentContext | None = None,
        open_templates: set[str] | None = None,
        in_parameter: bool = False,
    ):
        # Whether to render links to unknown articles as red links or normal links.
        self._red_links = red_links
        # Whether to expand transcluded templates.
        self._expand_templates = expand_templates
        # Whether this is part of a template parameter. These get inserted
        # somewhere in the template, so they are not wrapped in paragraphs.
        self._in_parameter = in_parameter

        self._pending_lists: list[str] = []

        # The newline that trails a wiki list item is stashed -- it cannot be decided
        # whether to emit it until the item is closed.
        self._pending_list_item_newline = False

        # Track the currently open tags.
        self._stack: list[str] = []

        # Whether each tag on the stack was opened by wiki markup (i.e. a
        # list item from "*", "#", ";" or ":"). Only li/dt/dd entries are True.
        self._opened_as_wiki: list[bool] = []

        # Track current templates to avoid a loop.
        self._open_templates = open_templates or set()

        self._context = context or {}

        # A place to lookup templates.
        if resolver is None:
            resolver = ArticleResolver()
        elif not isinstance(resolver, ArticleResolver):
            raise ValueError("resolver must be an instance of ArticleResolver")
        self._resolver = resolver

    def _maybe_open_tag(self, in_root: bool) -> str:
        """
        Handle the logic for whether this node gets wrapped in a list or a paragraph.
        """
        # If the node is not currently in the "root" Wikicode, nothing is done.
        if not in_root:
            return ""

        # Handle whether there's any lists to open.
        if self._pending_lists:
            # The overall algorithm for deciding which tags to open and which to
            # close is nuanced:
            #
            # 1. Calculate the portion of lists and list items that are identical.
            # 2. Close the end of what doesn't match.
            # 3. Open the new tags.
            result = ""

            # The currently open lists.
            stack_lists = [
                list_tag for list_tag in self._stack if list_tag in LIST_TAGS
            ]

            # Don't consider the latest list item to open in the comparison, it
            # always needs to be opened.
            shortest = min([len(stack_lists), len(self._pending_lists) - 1])
            # Find the index of the last matching item.
            for i in range(shortest):
                if stack_lists[i] != self._pending_lists[i]:
                    break
            else:
                i = shortest

            # Close anything past the matching items.
            for stack_node in reversed(stack_lists[i:]):
                result += self._close_stack(stack_node)

            # MediaWiki emits the newline that trailed a list item after the
            # closing tag (e.g. "</li>\n<li>"). Any stashed newlines are
            # flushed here, between closing and re-opening the list items.
            result += self._take_buffered_newlines()

            # Open any items that are left from the pending list.
            for tag in self._pending_lists[i:]:
                self._stack.append(tag)
                self._opened_as_wiki.append(tag in LIST_ITEM_CLOSING_TAGS)
                result += f"<{tag}>"

            # Reset the pending list.
            self._pending_lists = []
            return result

        # Paragraphs do not go inside of other elements.
        if not self._stack and not self._in_parameter:
            self._stack.append("p")
            self._opened_as_wiki.append(False)
            return "<p>"

        # Otherwise, do nothing.
        return ""

    def _close_stack(self, tag: str) -> str:
        """Close tags that are on the stack. It closes all tags until ``tag`` is found."""
        # For the given tag, close all tags behind it (in reverse order).
        result = ""
        while len(self._stack):
            current_tag = self._stack.pop()
            self._opened_as_wiki.pop()
            result += f"</{current_tag}>"

            if current_tag == tag:
                break

        return result

    def _take_buffered_newlines(self) -> str:
        """
        Return the newline buffered after a wiki list item, resetting the buffer.
        """
        if self._pending_list_item_newline:
            self._pending_list_item_newline = False
            return "\n"
        return ""

    def _inside_wiki_list_item(self) -> bool:
        """Whether the innermost open list item was created by wiki markup."""
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index] in LIST_ITEM_CLOSING_TAGS:
                return self._opened_as_wiki[index]
        return False

    def _get_last_table(self) -> int:
        """Return the index in the stack of the most recently opened table."""
        # Find the part of the stack since the last table was opened.
        last_table = -1
        for it, stack_tag in enumerate(self._stack):
            if stack_tag == "table":
                last_table = it

        # A table should always be found.
        assert last_table != -1

        return last_table

    def _maybe_open_tbody(self) -> str:
        """Return the HTML for opening a <tbody>, if one isn't already open."""
        try:
            self._stack.index("tbody", self._get_last_table())
        except ValueError:
            self._stack.append("tbody")
            self._opened_as_wiki.append(False)
            return "<tbody>"
        return ""

    def _fix_nodes(
        self,
        nodes_iterator: Iterator[StringMixIn] | list[StringMixIn],
    ) -> Generator[StringMixIn, None, None]:
        """
        Iterate through nodes making some fixes:

        * Skip comment nodes.
        * Combine adjacent text nodes.
        * Handle link trails.
        * Add proper spacing between table nodes.

        """
        prev_node = None
        for node in nodes_iterator:
            # Skip comment nodes.
            if isinstance(node, nodes.Comment):
                continue

            # Convert Wikilinks to the mwcomposerfromhell subclass.
            if isinstance(node, nodes.Wikilink):
                node = Wikilink(
                    str(node.title), str(node.text) if node.text is not None else None
                )

            # Two adjacent (after removing comment nodes) text nodes are combined.
            if isinstance(prev_node, nodes.Text) and isinstance(node, nodes.Text):
                # A removed comment strips any spaces on the line it was on,
                # plus a single newline. In order to get all whitespace, look at
                # both text nodes.
                prev = LINE_BREAK_SPACES_PATTERN.sub("", prev_node.value, count=1)
                current = SPACES_LINE_BREAK_PATTERN.sub("\n", node.value, count=1)

                prev_node = nodes.Text(value=prev + current)
                continue

            # The start of the text from a text node can be added to a link
            # occurring before it.
            elif isinstance(prev_node, Wikilink) and isinstance(node, nodes.Text):
                # Try to find a link trail and apply it to the previous link.
                # TODO This should NOT apply if the previous link was to an image.
                match = LINK_TRAIL_PATTERN.match(node.value)
                if match:
                    # The link gets the link trail added to the text.
                    prev_node = Wikilink(
                        str(prev_node.title),
                        str(prev_node.text) if prev_node.text is not None else None,
                        match[1],
                    )
                    # The text gets the link trailed removed from it.
                    node = nodes.Text(value=node.value[len(match[1]) :])

            # Adjacent table header or data nodes have a blank line between them.
            elif isinstance(prev_node, nodes.Tag) and isinstance(node, nodes.Tag):
                if (
                    prev_node.wiki_markup in TABLE_CELLS
                    and node.wiki_markup in TABLE_CELLS
                ):
                    yield prev_node
                    prev_node = nodes.Text(value="\n")

            # Otherwise, yield the previous node and store the current one.
            if prev_node:
                yield prev_node
            prev_node = node

        # Yield the last node.
        if prev_node:
            yield prev_node

    def _get_edit_link(self, canonical_title: CanonicalTitle, text: str) -> str:
        """Generate a link to an article's edit page."""
        url = self._resolver.get_edit_url(canonical_title)
        title = canonical_title.full_title + " (page does not exist)"
        return f'<a href="{url}" class="new" title="{title}">' + text + "</a>"

    def visit_Wikicode(
        self,
        node: wikicode.Wikicode,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        return "".join(
            map(
                lambda n: self.visit(n, in_root, ignore_whitespace),
                self._fix_nodes(iter(node.nodes)),
            )
        )

    def visit_Tag(
        self,
        node: nodes.Tag,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        result = ""

        # List tags require a parent tag to be opened first, but get grouped
        # together if one is already open.
        if node.wiki_markup in MARKUP_TO_LIST:
            list_tag, item_tag = MARKUP_TO_LIST[node.wiki_markup]
            # Mark that this tag needs to be opened.
            self._pending_lists.extend((list_tag, item_tag))

            # ul and ol cannot be inside of a dl and a dl cannot be in a ul or
            # ol.
            if node.wiki_markup in ("*", "#"):
                if "dl" in self._stack:
                    result += self._close_stack("dl")
            else:
                if "ol" in self._stack:
                    result += self._close_stack("ol")
                if "ul" in self._stack:
                    result += self._close_stack("ul")

        else:
            # The tag name is not part of the rendered content, so whitespace
            # handling (including buffered newlines) is skipped for it.
            tag = self.visit(node.tag, ignore_whitespace=True).lower()

            # nowiki tags do not end up in the resulting content, their contents
            # should appears as if this tag does not exist.
            if tag == "nowiki":
                if node.contents:
                    return self.visit(node.contents, in_root)
                return ""

            # noinclude and includeonly tags do not end up in the resulting
            # content. Whether or not their contents should appear depends on
            # whether we are currently being being transcluded.
            #
            # See https://www.mediawiki.org/wiki/Transclusion
            if tag == "noinclude":
                if not self._open_templates and node.contents:
                    return self.visit(node.contents)
                return ""
            if tag == "includeonly":
                if self._open_templates and node.contents:
                    return self.visit(node.contents)
                return ""

            # Maybe wrap the tag in a paragraph. This applies to inline tags,
            # such as bold and italics, and line breaks.
            if tag not in _NO_P_TAGS:
                if self._pending_lists:
                    # A new list item is about to open, so any buffered newline
                    # is emitted by _maybe_open_tag between the closing and
                    # opening tags (e.g. "</li>\n<li>").
                    result += self._maybe_open_tag(in_root)
                else:
                    # Inline content continues a list item, so a buffered
                    # newline is emitted before it (as MediaWiki does).
                    result += self._take_buffered_newlines()
                    result += self._maybe_open_tag(in_root)
            else:
                # Block content ends the text of a list item, so a buffered
                # newline is swallowed.
                self._pending_list_item_newline = False

            # If a <tr> tag is being opened directly by its wikitext (e.g.
            # "|-"), ensure it is wrapped in a <tbody>.
            if tag == "tr" and "table" in self._stack:
                result += self._maybe_open_tbody()

            # If we're opening a table header or data element, ensure that a row
            # is already open.
            if node.wiki_markup in TABLE_CELLS:
                # Open a new row if not currently in a row.
                try:
                    self._stack.index("tr", self._get_last_table())
                except ValueError:
                    # Ensure the row is wrapped in a <tbody>.
                    result += self._maybe_open_tbody()
                    self._stack.append("tr")
                    self._opened_as_wiki.append(False)
                    result += "<tr>\n"

            # Because we sometimes open a new row without the contents directly
            # tied to it (see above), we need to ensure that old rows are closed
            # before opening a new one.
            elif node.wiki_markup in TABLE_ROWS:
                # If a row is currently open, close it.
                try:
                    self._stack.index("tr", self._get_last_table())
                    result += self._close_stack("tr") + "\n"
                except ValueError:
                    pass

            # Certain tags are blacklisted from being parsed and get escaped instead.
            valid_tag = tag not in {"a"}

            # Create an HTML tag.
            stack_open = "<" + tag
            for attr in node.attributes:
                # Extensions attributes should not be expanded. Replace the
                # value with a Text node (instead of Wikicode).
                #
                # TODO It would be better to handle this in visit_Attribute, but
                # that doens't have enough context to do so currently.
                if tag == "pre":
                    attr = extras.Attribute(
                        name=attr.name,
                        value=nodes.Text(value=str(attr.value)),
                        quotes=attr.quotes,
                        pad_first=attr.pad_first,
                        pad_before_eq=attr.pad_before_eq,
                        pad_after_eq=attr.pad_after_eq,
                    )

                stack_open += self.visit(attr)
            if node.self_closing:
                stack_open += " /"
            stack_open += ">"
            if not valid_tag:
                stack_open = html.escape(stack_open)
            result += stack_open

            # The documentation says padding is BEFORE the final >, but for
            # table nodes it seems to be the padding after it
            if node.wiki_markup in {"{|"} | TABLE_ROWS:
                result += node.padding

            # If this is not a self-closing tag, add it to the stack.
            if not node.self_closing:
                self._stack.append(tag)
                self._opened_as_wiki.append(False)

        # Handle anything inside of the tag.
        if node.contents:
            # Ignore whitespace if it is already being ignored or this is a
            # <pre> tag.
            ignore_whitespace = ignore_whitespace or tag == "pre"
            result += self.visit(node.contents, ignore_whitespace=ignore_whitespace)

        # If this is not self-closing, close this tag and any other open tags
        # after it.
        # TODO This only happens to work because lists are not self-closing.
        if not node.self_closing:
            stack_end = self._close_stack(tag)
            if not valid_tag:
                stack_end = html.escape(stack_end)
            result += stack_end

        return result

    def visit_Attribute(
        self,
        node: extras.Attribute,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        # Render the name of the attribute.
        name = self.visit(node.name).lower()

        if node.value is not None:
            # Render the value, and then sanitize it a bit:
            # * Remove white space prefix / suffix.
            # * Replace new lines with spaces.
            # * Undo the HTML entity conversion for ampersands.
            # * Normalize named entities to numeric character references.
            value = self.visit(node.value)
            value = value.strip().replace("\n", " ").replace("&amp;", "&")
            value = NAMED_ENTITY_PATTERN.sub(
                lambda match: _normalize_named_entity(match.group(1)), value
            )

        else:
            # The value defaults to a blank string, if not provided.
            value = ""

            # If there's a trailing / on the tag, it is really a self-closing tag.
            if name and name[-1] == "/":
                name = name[:-1]

        # Return the attribute.
        return f'{node.pad_first}{name}="{value}"'

    def visit_Heading(
        self,
        node: nodes.Heading,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        title = self.visit(node.title).strip()
        section_id = _escape_section_id(title)
        return (
            f'<h{node.level}><span class="mw-headline" id="{section_id}">'
            f"{title}</span></h{node.level}>"
        )

    def visit_Wikilink(
        self,
        node: Wikilink,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        result = self._maybe_open_tag(in_root)

        # Get the rendered title.
        title = self.visit(node.title)
        canonical_title = self._resolver.resolve_article(title, default_namespace="")
        url = self._resolver.get_article_url(canonical_title)
        # The text is either what was provided or the non-canonicalized title.
        if node.text:
            text = self.visit(node.text)
        else:
            text = title
        text += node.trail or ""

        # Figure out whether the article exists or not.
        article_exists = True
        if self._red_links:
            try:
                self._resolver.get_article(title, default_namespace="")
            except ArticleNotFound:
                article_exists = False

        # Display text can be optionally specified. Fall back to the article
        # title if it is not given.
        if article_exists:
            return (
                result
                + f'<a href="{url}" title="{canonical_title.title}">'
                + text
                + "</a>"
            )
        else:
            return result + self._get_edit_link(canonical_title, text)

    def visit_ExternalLink(
        self,
        node: nodes.ExternalLink,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        """
        Generate the HTML for an external link.

        External links come in a few forms:

        * A raw link: https://en.wikipedia.org/
        * A bracketed link: [https://en.wikipedia.org/]
        * A link with a title: [https://en.wikipedia.org/ Wikipedia]
        """
        result = self._maybe_open_tag(in_root)

        # Display text can be optionally specified. Fall back to the URL if it
        # is not given.
        text = self.visit(node.title or node.url)

        extra = ""
        if not node.brackets:
            extra = 'rel="nofollow" class="external free" '

        return (
            result
            + "<a "
            + extra
            + 'href="'
            + self.visit(node.url)
            + '">'
            + text
            + "</a>"
        )

    def visit_Comment(
        self,
        node: nodes.Comment,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        """HTML comments just get ignored."""
        return ""

    def visit_Text(
        self,
        node: nodes.Text,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        """
        Handle a text element, including HTML escaping contents.

        This has some special logic in it to deal with spacing, this includes:
        * Handling of preformatted text.
        * Paragraphs.

        """
        # Escape HTML entities in the text.
        text_result: str = html.escape(node.value, quote=False)

        # Certain tags avoid any special whitespace handling, e.g. <pre> tags
        # and template keys. Just return the contents after escaping HTML
        # entities.
        if ignore_whitespace:
            return text_result

        result = ""

        # Each line of content is handled separately.
        lines: list[str] = list(filter(None, text_result.splitlines(keepends=True)))

        # This needs to be a new-line and start with a space.
        start = 0
        in_section_pre = False
        for it, line in enumerate(lines):
            # The first line can only be preformatted if:
            # * It is in the root Wikicode object.
            # * It is not in a template parameter.
            # * The stack is empty.
            # * There are not any pending lists.
            if it == 0 and (
                not in_root or self._in_parameter or self._stack or self._pending_lists
            ):
                continue

            # If the line is purely whitespace (+ a new-line) then it is part
            # of whatever the current section is.
            if len(line) > 1 and not line.strip():
                continue

            # Calculate when text changes to/from normal text to preformatted
            # text.
            #
            # The first clause describes what is necessary for preformatted
            # text, a line starting with a space, some text content (followed by
            # a new-line).
            #
            # Note that lines that are purely whitespace are caught above.
            if (len(line) > 2 and line[0] == " ") != in_section_pre:
                # If this is the start of a new section, add the previous one.
                if in_section_pre:
                    # The first space at the start of each line gets removed.
                    result += (
                        "<pre>"
                        + "".join(map(lambda line: line[1:], lines[start:it]))
                        + "</pre>"
                    )
                else:
                    result += self._handle_text("".join(lines[start:it]), in_root)

                start = it
                in_section_pre = not in_section_pre

        # Need to handle the final section.
        if in_section_pre:
            # The first space at the start of each line gets removed.
            result += (
                "<pre>"
                + "".join(map(lambda line: line[1:], lines[start:]))
                + "</pre>\n"
            )
        else:
            result += self._handle_text("".join(lines[start:]), in_root)

        return result

    def _handle_text(self, text_result: str, in_root: bool) -> str:
        """The raw text node handler, this has the logic for opening paragraphs."""
        result = ""

        # Handle newlines, which modify paragraphs and how elements get closed.
        # Filter out blank strings after splitting on newlines.
        chunks = list(filter(None, LINE_BREAK_PATTERN.split(text_result)))

        for it, chunk in enumerate(chunks):
            # Each chunk will either be all newlines, or just content.
            if "\n" in chunk:
                # Lines which only consist of whitespace get normalized to empty.
                line_breaks = len(chunk.replace(" ", ""))

                if it > 0 or line_breaks == 1 or line_breaks == 2:
                    if self._inside_wiki_list_item() and line_breaks == 1:
                        # The newline that trails a wiki list item is buffered
                        # and emitted after the item closes.
                        self._pending_list_item_newline = True
                    else:
                        result += "\n"

                # If more than two newlines exist, close previous paragraphs.
                if line_breaks >= 2:
                    result += self._close_stack("p")

                # If this node isn't nested inside of anything else it might be
                # wrapped in a paragraph.
                if not self._stack and in_root and not self._in_parameter:
                    # A paragraph with a line break is added for every two
                    # additional newlines.
                    additional_p = max((line_breaks - 2) // 2, 0)
                    result += additional_p * "<p><br />\n</p>"

                    # If there is more content after this set of newlines, or
                    # this is the last chunk of content and there are 3 line
                    # breaks.
                    last_chunk = it == len(chunks) - 1
                    if not last_chunk or (last_chunk and line_breaks == 3):
                        result += "<p>"
                        self._stack.append("p")
                        self._opened_as_wiki.append(False)

                        # An odd number of newlines get a line break inside of
                        # the paragraph.
                        if line_breaks > 1 and line_breaks % 2 == 1:
                            result += "<br />\n"
            else:
                if self._pending_lists:
                    result += self._maybe_open_tag(in_root)
                else:
                    # Buffered newlines are emitted at the start of any content
                    # that continues a list item (e.g. between the lines of a
                    # multi-line item).
                    result += self._take_buffered_newlines()
                    result += self._maybe_open_tag(in_root)
                result += chunk

        return result

    def _visit_param(
        self, node: wikicode.Wikicode, ignore_whitespace: bool = False
    ) -> str:
        """
        Render the name, value, or default value of a template parameter.

        A list in a parameter also ends there, so it is kept separate from any
        lists (and other tags) which are currently open. Likewise, a parameter
        does not end the list which the template is in.
        """
        # Anything else might continue what is open, e.g. the rows of a table.
        if (
            not self._inside_wiki_list_item()
            and not node.filter_templates()
            and not node.filter_tags(
                matches=lambda tag: tag.wiki_markup in MARKUP_TO_LIST
            )
        ):
            return self.visit(node, ignore_whitespace=ignore_whitespace)

        composer = WikicodeToHtmlComposer(
            resolver=self._resolver,
            red_links=self._red_links,
            expand_templates=self._expand_templates,
            context=self._context,
            open_templates=self._open_templates,
            in_parameter=True,
        )
        result = composer.visit(node, in_root=True, ignore_whitespace=ignore_whitespace)
        result += composer.close_all()
        # The newline after the last list item is still part of the parameter.
        return result + composer._take_buffered_newlines()

    def visit_Template(
        self,
        node: nodes.Template,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        """
        Handle a transclusion. This can be one of several things (in order):

        1. A substitution.
        2. A variable.
        3. A call to a parser function.
        4. A template transclusion.

        """
        # Render the key into a string. This handles weird nested cases, e.g.
        # {{f{{text|oo}}bar}}.
        template_name = self.visit(node.name).strip()

        # Because each parameter's name and value might include other templates,
        # etc. these need to be rendered in the context of the template call.
        context: list[tuple[str, str, bool]] = []
        # The rendered parameters as they appear in the template call.
        call_params: list[str] = []
        for param in node.params:
            # See https://meta.wikimedia.org/wiki/Help:Template#Parameters
            # for information about stripping whitespace around parameters.
            param_name = self._visit_param(param.name, ignore_whitespace=True).strip()
            param_value = self._visit_param(param.value)

            call_params.append(
                f"{param.name}={param_value}" if param.showkey else param_value
            )

            # Only named parameters strip whitespace around the value.
            if param.showkey:
                param_value = param_value.strip()

            # Append them to a list so the order is kept the same.
            context.append((param_name, param_value, param.showkey))

        # Handle subst / safesubst.
        start, _, more = template_name.partition(":")
        # TODO This is a bit hacked together right now.
        if start.strip() in ("subst", "safesubst"):
            template_name = more
            if self._expand_templates:
                return str(node)

        # Check if a variable is being used.
        #
        # https://www.mediawiki.org/wiki/Help:Magic_words#Variables
        try:
            function = self._resolver.get_magic_word(template_name)
        except MagicWordNotFound:
            pass
        else:
            return self._maybe_open_tag(in_root) + function()

        # if the name starts with a # it is a parser function.
        if template_name and template_name[0] == "#":
            parts = template_name.partition(":")
            function_name: str = parts[0]
            template_param: str = parts[2]
            try:
                parser_function = self._resolver.get_parser_function(function_name)
            except ParserFunctionNotFound:
                # If the parser function isn't found for whatever reason the
                # raw text gets used.
                return str(node)
            else:
                # Call the function with the current template call (and any
                # parent template call information).
                return self._maybe_open_tag(in_root) + parser_function(
                    template_param, context, self._context
                )

        # Otherwise, this is a normal template.

        # Ensure that we don't end up in an infinite loop of templates.
        # TODO This should check the canonical template name.
        if template_name in self._open_templates:
            raise TemplateLoop(template_name)
        self._open_templates.add(template_name)

        try:
            template = self._resolver.get_article(template_name, "Template")
        except ArticleNotFound as e:
            # Template was not found.
            result = self._maybe_open_tag(in_root)

            # When transcluding a non-template
            if self._red_links:
                # Render an edit link.
                canonical_title = e.args[0]

                # Remove it from the open templates.
                self._open_templates.remove(template_name)

                return result + self._get_edit_link(canonical_title, template_name)
            else:
                # Remove it from the open templates.
                self._open_templates.remove(template_name)

                # Otherwise, simply output the template call (with the parameters
                # rendered).
                call = "|".join([str(node.name), *call_params])
                return result + self._maybe_open_tag(in_root) + "{{" + call + "}}"
        else:
            # Render the template in only the context of its parameters. Note
            # that parameters might shadow each other, but that's OK.
            template_context = {c[0]: c[1] for c in context}

            composer = WikicodeToHtmlComposer(
                resolver=self._resolver,
                red_links=self._red_links,
                expand_templates=self._expand_templates,
                context=template_context,
                open_templates=self._open_templates,
                in_parameter=self._in_parameter,
            )
            result = composer.visit(template, in_root and self._expand_templates)
            # Ensure the stack is closed at the end.
            result += composer.close_all()

            # Remove it from the open templates.
            self._open_templates.remove(template_name)

            return result

    def visit_Argument(
        self,
        node: nodes.Argument,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        # There's no provided values, so just render the string.
        # Templates have special handling for Arguments.
        param_name = self.visit(node.name).strip()

        # Get the parameter's value from the context (the call to the
        # template we're rendering).
        try:
            return self._context[param_name]
        except KeyError:
            # No parameter with this name was given.

            # Use a default value if it exists, otherwise just render the
            # parameter as a string.
            if node.default is not None:
                # Render the default value.
                return self._visit_param(node.default)

            else:
                return str(node)

    def visit_HTMLEntity(
        self,
        node: nodes.HTMLEntity,
        in_root: bool = False,
        ignore_whitespace: bool = False,
    ) -> str:
        # Write the original HTML entity, but normalize named entities to
        # their numeric character reference, as MediaWiki does (e.g. "&nbsp;"
        # becomes "&#160;"). The HTML-escaped characters (&amp; &lt; &gt;
        # &quot;) keep their named form.
        result = self._maybe_open_tag(in_root)
        if node.named:
            return result + _normalize_named_entity(node.value)
        return result + str(node)

    def compose(self, node: StringMixIn) -> str:
        """Converts Wikicode or Node objects to HTML."""
        try:
            return self.visit(node, True) + self.close_all()
        except TemplateLoop as e:
            # The template name is the first argument.
            template_name = e.args[0]
            # TODO Should this create an ExternalLink and use that?
            canonical_title = self._resolver.resolve_article(template_name, "Template")
            url = self._resolver.get_article_url(canonical_title)
            return (
                '<p><span class="error">Template loop detected: '
                + '<a href="{url}" title="{template_name}">{template_name}</a>'
                + "</span>\n</p>"
            ).format(url=url, template_name=canonical_title.full_title)

    def close_all(self) -> str:
        """Close all items on the stack."""
        return "".join(f"</{current_tag}>" for current_tag in reversed(self._stack))
