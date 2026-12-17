"""Formula custom functions reuse code without reusing evaluation data."""

from bde_xbrl_editor.taxonomy.models import CustomFunctionDefinition, CustomFunctionStep
from bde_xbrl_editor.validation.formula import xfi_functions


def test_nested_function_steps_compile_once_per_parser(monkeypatch):
    namespace = "urn:formula-test"
    namespaces = {"cf": namespace}
    definitions = (
        CustomFunctionDefinition(
            name="{urn:formula-test}outer",
            namespace=namespace,
            local_name="outer",
            prefix="cf",
            input_names=("arg",),
            input_types=("xs:integer",),
            output_type="xs:integer",
            steps=(
                CustomFunctionStep("cf:inner($arg)", name="incremented"),
                CustomFunctionStep("$incremented * 2", is_output=True),
            ),
            namespaces=namespaces,
        ),
        CustomFunctionDefinition(
            name="{urn:formula-test}inner",
            namespace=namespace,
            local_name="inner",
            prefix="cf",
            input_names=("arg",),
            input_types=("xs:integer",),
            output_type="xs:integer",
            steps=(CustomFunctionStep("$arg + 1", is_output=True),),
            namespaces=namespaces,
        ),
    )
    normalize = xfi_functions._normalize_custom_function_expression
    compiled = []

    def record_compile(expression):
        compiled.append(expression)
        return normalize(expression)

    monkeypatch.setattr(xfi_functions, "_normalize_custom_function_expression", record_compile)
    callback = xfi_functions._make_custom_function_callback([definitions[0]], definitions)
    assert [callback(value) for value in (1, 3, 0)] == [4, 8, 2]
    assert compiled == ["cf:inner($arg)", "$arg + 1", "$incremented * 2"]

    fresh_callback = xfi_functions._make_custom_function_callback([definitions[0]], definitions)
    assert fresh_callback(5) == 12
    assert len(compiled) == 6
