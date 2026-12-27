from __future__ import annotations

import unittest

from natfrp_lucky.templating import resolve_mapping_payload, resolve_mapping_record
from natfrp_lucky.validation import ValidationError
from natfrp_lucky.variables import (
    has_template_syntax,
    normalize_variable_name,
    normalize_variable_value,
    normalize_variables,
    render_template,
    validate_variable_definitions,
)


class VariablesTests(unittest.TestCase):
    def test_normalize_variables_accepts_mapping_and_list(self) -> None:
        self.assertEqual(
            normalize_variables({" host ": " 10.0.0.5 ", "port": 8080}),
            {"host": "10.0.0.5", "port": "8080"},
        )
        self.assertEqual(
            normalize_variables(
                [{"name": "host", "value": "10.0.0.5"}, {"name": "port", "value": "8080"}]
            ),
            {"host": "10.0.0.5", "port": "8080"},
        )
        self.assertEqual(normalize_variables(None), {})

    def test_normalize_variables_rejects_invalid_entries(self) -> None:
        with self.assertRaisesRegex(ValidationError, "变量名不能为空"):
            normalize_variable_name(" ")
        with self.assertRaisesRegex(ValidationError, "变量名不能包含"):
            normalize_variable_name("a b")
        with self.assertRaisesRegex(ValidationError, "变量名不能包含"):
            normalize_variable_name("a{b")
        with self.assertRaisesRegex(ValidationError, "变量值必须是字符串"):
            normalize_variable_value({"nested": "x"})
        with self.assertRaisesRegex(ValidationError, "变量名重复"):
            normalize_variables([{"name": "a", "value": "1"}, {"name": "a", "value": "2"}])
        with self.assertRaisesRegex(ValidationError, "全局变量必须是对象或数组"):
            normalize_variables("host=10.0.0.5")

    def test_render_template_basic_nested_and_whitespace(self) -> None:
        variables = {"host": "10.0.0.5", "port": "8080", "origin": "{{host}}:{{ port }}"}
        self.assertEqual(render_template("http://{{host}}:{{port}}", variables), "http://10.0.0.5:8080")
        self.assertEqual(render_template("{{ origin }}", variables), "10.0.0.5:8080")
        self.assertEqual(render_template("plain text", variables), "plain text")
        self.assertEqual(render_template("no braces", {}), "no braces")

    def test_render_template_reports_missing_malformed_and_cycle(self) -> None:
        with self.assertRaisesRegex(ValidationError, "未定义的变量：missing"):
            render_template("{{missing}}", {})
        with self.assertRaisesRegex(ValidationError, "变量引用格式不正确"):
            render_template("{{host", {"host": "x"})
        with self.assertRaisesRegex(ValidationError, "变量循环引用：a → b → a"):
            render_template("{{a}}", {"a": "{{b}}", "b": "{{a}}"})
        with self.assertRaisesRegex(ValidationError, "变量循环引用：a → a"):
            render_template("{{a}}", {"a": "prefix-{{a}}"})

    def test_validate_variable_definitions_wraps_errors(self) -> None:
        with self.assertRaisesRegex(ValidationError, "变量 a 定义无效：变量循环引用"):
            validate_variable_definitions({"a": "{{b}}", "b": "{{a}}"})
        validate_variable_definitions({"host": "10.0.0.5", "url": "http://{{host}}"})

    def test_has_template_syntax(self) -> None:
        self.assertTrue(has_template_syntax("{{host}}"))
        self.assertTrue(has_template_syntax("oops {{"))
        self.assertFalse(has_template_syntax("plain"))
        self.assertFalse(has_template_syntax(None))


class MappingTemplatingTests(unittest.TestCase):
    def test_resolve_mapping_payload_renders_and_stores_templates(self) -> None:
        values = resolve_mapping_payload(
            {
                "name": "{{app}} 站点",
                "domains": "{{host}}.example.com",
                "local_ip": "{{host}}",
                "local_port": "{{port}}",
            },
            None,
            {"app": "blog", "host": "10.0.0.5", "port": "8080"},
        )
        self.assertEqual(values["name"], "blog 站点")
        self.assertEqual(values["domains"], "10.0.0.5.example.com")
        self.assertEqual(values["local_ip"], "10.0.0.5")
        self.assertEqual(values["local_port"], 8080)
        self.assertEqual(
            values["templates"],
            '{"name": "{{app}} 站点", "domains": "{{host}}.example.com", '
            '"local_ip": "{{host}}", "local_port": "{{port}}"}',
        )

    def test_resolve_mapping_payload_rerenders_existing_templates(self) -> None:
        existing = {
            "id": 1,
            "name": "博客",
            "domains": ["10.0.0.5.example.com"],
            "local_ip": "10.0.0.5",
            "local_port": 8080,
            "templates": {
                "domains": "{{host}}.example.com",
                "local_ip": "{{host}}",
                "local_port": "{{port}}",
            },
        }
        values = resolve_mapping_payload(
            {"enabled": False},
            existing,
            {"host": "10.0.0.9", "port": "9090"},
        )
        self.assertEqual(values["domains"], "10.0.0.9.example.com")
        self.assertEqual(values["local_ip"], "10.0.0.9")
        self.assertEqual(values["local_port"], 9090)
        self.assertEqual(values["enabled"], 0)

    def test_resolve_mapping_payload_literal_update_removes_template(self) -> None:
        existing = {
            "id": 1,
            "name": "博客",
            "domains": ["blog.example.com"],
            "local_ip": "10.0.0.5",
            "local_port": 8080,
            "templates": {"local_ip": "{{host}}"},
        }
        values = resolve_mapping_payload({"local_ip": "10.0.0.8"}, existing, {"host": "10.0.0.5"})
        self.assertEqual(values["local_ip"], "10.0.0.8")
        self.assertEqual(values["templates"], "{}")

    def test_resolve_mapping_payload_reports_label_and_name(self) -> None:
        with self.assertRaisesRegex(ValidationError, "映射「博客」的内网端口模板解析失败：未定义的变量：port"):
            resolve_mapping_payload(
                {"name": "博客", "local_port": "{{port}}"}, None, {}
            )

    def test_resolve_mapping_record(self) -> None:
        mapping = {
            "id": 1,
            "name": "博客",
            "domains": ["10.0.0.5.example.com"],
            "local_ip": "10.0.0.5",
            "local_port": 8080,
            "templates": {"domains": "{{host}}.example.com", "local_ip": "{{host}}"},
        }
        values = resolve_mapping_record(mapping, {"host": "10.0.0.9"})
        self.assertIsNotNone(values)
        assert values is not None
        self.assertEqual(values["domains"], "10.0.0.9.example.com")
        self.assertEqual(values["local_ip"], "10.0.0.9")
        self.assertEqual(values["local_port"], 8080)
        self.assertIn('"domains": "{{host}}.example.com"', values["templates"])
        self.assertIsNone(resolve_mapping_record({**mapping, "templates": {}}, {"host": "x"}))

    def test_resolve_mapping_record_reports_invalid_after_variable_change(self) -> None:
        mapping = {
            "id": 1,
            "name": "博客",
            "domains": ["blog.example.com"],
            "local_ip": "10.0.0.5",
            "local_port": 8080,
            "templates": {"local_ip": "{{host}}"},
        }
        with self.assertRaisesRegex(ValidationError, "映射「博客」的配置在变量更新后不合法"):
            resolve_mapping_record(mapping, {"host": "not-an-ip"})


if __name__ == "__main__":
    unittest.main()
