"""Lazy, evaluation-local XML view shared by Formula paths and node filters."""

from __future__ import annotations

from functools import cached_property
from typing import Any

from lxml import etree

from bde_xbrl_editor.instance.models import Fact, XbrlInstance
from bde_xbrl_editor.instance.serializer import build_fact_tree

_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


class FactView:
    def __init__(self, instance: XbrlInstance) -> None:
        self.instance = instance

    @cached_property
    def tree(self) -> tuple[etree._Element, dict[int, etree._Element]]:
        root, elements = build_fact_tree(self.instance)
        root.tag = "formula-instance"
        # The parser exposes effective xml:lang on detached facts. Keep that
        # behaviour for node filters even when the language is on a tuple.
        for element in elements.values():
            language = element.getparent().get(_XML_LANG)
            if language is not None and _XML_LANG not in element.attrib:
                element.set(_XML_LANG, language)
        return root, elements

    @cached_property
    def xpath_root(self) -> Any:
        from elementpath.tree_builders import get_node_tree

        # A document with leading comments otherwise produces a document node,
        # shifting relative paths such as ./tx:A one level above the facts.
        return get_node_tree(self.tree[0], fragment=True)

    def element(self, fact: Fact) -> etree._Element:
        return self.tree[1][id(fact)]

    def node(self, fact: Fact) -> Any:
        return self.xpath_root.elements[self.element(fact)]
