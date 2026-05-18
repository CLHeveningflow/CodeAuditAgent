"""
Tree-sitter based source code summarizer.

Produces a JSON file describing all code definitions (functions, methods,
classes, structs, macros, global variables, etc.) across a source directory.
Supports C, C++, Go, Python, and Java.

Output format per spec: each file maps to an array of structure objects,
each with {type, name, start_line, end_line, children?, ...language fields}.
"""

import os
import json
import logging

from tree_sitter import Language, Parser

logger = logging.getLogger(__name__)


# ── helpers ──────────────────────────────────────────────────────────────

def _node_text(node):
    """Return the source text of a node as str."""
    t = node.text
    if isinstance(t, bytes):
        return t.decode("utf-8", errors="replace")
    return t


def _line(node):
    """1-based start line."""
    return node.start_point.row + 1


def _end_line(node):
    """1-based end line (inclusive)."""
    return node.end_point.row + 1


def _named_children(node):
    """Return all named children of a node."""
    return [c for c in node.children if c.is_named]


def _child_text(node, field_name):
    """Return the source text of a named field child, or None."""
    c = node.child_by_field_name(field_name)
    return _node_text(c) if c else None


def _walk_to_name(node, stop_types):
    """Walk down children looking for an identifier-type node, returning its text."""
    if node is None:
        return None
    if node.type in stop_types:
        return _node_text(node)
    for child in node.children:
        result = _walk_to_name(child, stop_types)
        if result is not None:
            return result
    return None


def _c_cpp_name_from_declarator(decl_node):
    """Extract the function/variable/typedef name from a C/C++ declarator node.

    Handles: function_declarator, pointer_declarator, array_declarator,
    parenthesized_declarator, qualified_identifier, template_function,
    operator_name, destructor_name, field_identifier.
    """
    if decl_node is None:
        return None

    # Direct identifier types
    if decl_node.type in ("identifier", "field_identifier", "type_identifier",
                          "namespace_identifier"):
        return _node_text(decl_node)

    # For function_declarator, the name is in the 'declarator' field
    if decl_node.type == "function_declarator":
        inner = decl_node.child_by_field_name("declarator")
        return _c_cpp_name_from_declarator(inner)

    # qualified_identifier: a::b::c  → return full text
    if decl_node.type == "qualified_identifier":
        return _node_text(decl_node)

    # template_function: foo<T>  → name is the identifier child
    if decl_node.type == "template_function":
        for c in decl_node.children:
            if c.type == "identifier":
                return _node_text(c)

    # operator_name / destructor_name: return text directly
    if decl_node.type in ("operator_name", "destructor_name"):
        return _node_text(decl_node)

    # pointer_declarator, array_declarator, parenthesized_declarator:
    # walk down to inner declarator
    inner = decl_node.child_by_field_name("declarator")
    if inner:
        return _c_cpp_name_from_declarator(inner)

    # Last resort: recurse into children
    for child in decl_node.children:
        result = _c_cpp_name_from_declarator(child)
        if result:
            return result

    return None


def _c_cpp_parameters(param_list_node):
    """Extract parameter list from a parameter_list node.

    Returns list of {name, type} dicts.
    """
    if param_list_node is None:
        return []
    params = []
    for child in param_list_node.named_children:
        if child.type == "parameter_declaration":
            name = None
            param_type = None
            decl = child.child_by_field_name("declarator")
            type_node = child.child_by_field_name("type")
            if decl:
                name = _c_cpp_name_from_declarator(decl)
            if type_node:
                param_type = _node_text(type_node)
            params.append({"name": name, "type": param_type})
        elif child.type == "optional_parameter_declaration":
            # ... varargs
            type_node = child.child_by_field_name("type")
            params.append({"name": "...", "type": _node_text(type_node) if type_node else None})
    return params


def _c_cpp_return_type(func_node):
    """Extract return type text from a function_definition node."""
    type_node = func_node.child_by_field_name("type")
    if type_node:
        return _node_text(type_node)
    # For functions without explicit return type, check storage class
    # (tree-sitter puts 'void' as type, or auto/decltype)
    return None


def _c_cpp_signature(func_node):
    """Build a human-readable function signature string."""
    name = _c_cpp_name_from_declarator(func_node.child_by_field_name("declarator"))
    ret = _c_cpp_return_type(func_node)
    params_text = _child_text(func_node.child_by_field_name("declarator"), "parameters") if func_node.child_by_field_name("declarator") else None

    sig = ""
    if ret:
        sig += ret + " "
    if name:
        sig += name
    if params_text:
        sig += params_text
    else:
        sig += "()"
    return sig.strip()


def _class_bases(class_node):
    """Extract base class list from C++ class/struct specifier.

    Returns list of {name, access} dicts.
    """
    bases = []
    # base_class_clause is a regular child, not a named field in tree-sitter-cpp
    base_clause = None
    for child in class_node.children:
        if child.type == "base_class_clause":
            base_clause = child
            break

    if not base_clause:
        return bases

    # tree-sitter-cpp has two possible structures:
    # 1. Named children: [access_specifier, type_identifier] (flat list)
    # 2. Named children: [base_class_clause_item, ...] (legacy)
    current_access = "private"  # default for class
    current_name = None

    for child in base_clause.named_children:
        if child.type == "base_class_clause_item":
            # Legacy structure
            access = "private"
            name = None
            for sub in child.children:
                if sub.type in ("public", "protected", "private"):
                    access = sub.type
                elif sub.is_named:
                    name = _node_text(sub)
            if name:
                bases.append({"name": name, "access": access})
        elif child.type == "access_specifier":
            current_access = _node_text(child).strip()
        elif child.type == "type_identifier":
            current_name = _node_text(child)
            if current_name:
                bases.append({"name": current_name, "access": current_access})
                current_name = None
        elif child.type == ",":
            pass  # separator between bases
        elif child.is_named:
            # Other named types: catch-all for future grammar changes
            bases.append({"name": _node_text(child), "access": current_access})

    return bases


def _container_body_children(body_node, language_config, source_bytes):
    """Recursively collect structure children from a container body node."""
    if body_node is None:
        return []
    children = []
    for child in body_node.named_children:
        structure = _extract_single_node(child, language_config, source_bytes)
        if structure:
            children.append(structure)
    return children


def _extract_single_node(node, language_config, source_bytes):
    """Extract a single structure from a tree-sitter node, if its type is recognized.

    Returns a dict or None.
    """
    extractors = language_config.get("structure_types", {})
    container_types = language_config.get("container_types", set())

    if node.type in extractors:
        return extractors[node.type](node, language_config, source_bytes)

    # Also check if it's a container (for generic nested extraction)
    if node.type in container_types and node.type not in extractors:
        # Generic container handling: extract name + children
        return _generic_container(node, language_config, source_bytes)

    return None


def _generic_container(node, language_config, source_bytes):
    """Generic container extraction for types not in the extractor map."""
    body = node.child_by_field_name("body")
    children = _container_body_children(body, language_config, source_bytes)

    result = {
        "type": node.type,
        "name": "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if children:
        result["children"] = children
    return result


# ── C extractors ─────────────────────────────────────────────────────────

def _extract_c_function(node, config, src):
    decl = node.child_by_field_name("declarator")
    name = _c_cpp_name_from_declarator(decl)
    body = node.child_by_field_name("body")

    result = {
        "type": "function_definition",
        "name": name or "",
        "start_line": _line(node),
        "end_line": _end_line(body) if body else _end_line(node),
        "signature": _c_cpp_signature(node),
        "return_type": _c_cpp_return_type(node),
    }

    if decl:
        func_decl = None
        for c in decl.children:
            if c.type == "function_declarator":
                func_decl = c
                break
        if func_decl is None:
            func_decl = decl
        params_node = func_decl.child_by_field_name("parameters")
        params = _c_cpp_parameters(params_node)
        if params:
            result["parameters"] = params

    return result


def _extract_c_struct(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    fields = []
    children = []

    if body:
        for child in body.named_children:
            if child.type == "field_declaration":
                field_info = _extract_field_declaration(child)
                if field_info:
                    fields.append(field_info)
            else:
                # Other named nodes inside struct body (e.g., inner struct, union, enum)
                sub = _extract_single_node(child, config, src)
                if sub:
                    children.append(sub)

    result = {
        "type": "struct_specifier",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "fields": fields,
    }
    if children:
        result["children"] = children
    return result


def _extract_c_union(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    fields = []
    if body:
        for child in body.named_children:
            if child.type == "field_declaration":
                field_info = _extract_field_declaration(child)
                if field_info:
                    fields.append(field_info)

    result = {
        "type": "union_specifier",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if fields:
        result["fields"] = fields
    return result


def _extract_c_enum(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    members = []
    if body:
        for child in body.named_children:
            if child.type == "enumerator":
                mem_name = _child_text(child, "name")
                mem_value = _child_text(child, "value")
                members.append({"name": mem_name or "", "value": mem_value})
    result = {
        "type": "enum_specifier",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if members:
        result["members"] = members
    return result


def _extract_c_typedef(node, config, src):
    decl = node.child_by_field_name("declarator")
    name = _c_cpp_name_from_declarator(decl)
    type_node = node.child_by_field_name("type")
    return {
        "type": "type_definition",
        "name": name or "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "underlying_type": _node_text(type_node) if type_node else None,
    }


def _extract_c_declaration(node, config, src):
    """Global variable or function prototype declaration."""
    decl = node.child_by_field_name("declarator")
    name = _c_cpp_name_from_declarator(decl)
    type_node = node.child_by_field_name("type")

    # Check if it's a function prototype (has function_declarator)
    is_func_proto = False
    if decl:
        for c in decl.children:
            if c.type == "function_declarator":
                is_func_proto = True
                break

    result = {
        "type": "declaration",
        "name": name or "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if type_node:
        result["var_type"] = _node_text(type_node)
    if is_func_proto:
        result["signature"] = _c_cpp_signature(node)
    return result


def _extract_c_preproc_def(node, config, src):
    name_node = node.child_by_field_name("name")
    value_node = node.child_by_field_name("value")
    return {
        "type": "preproc_def",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "value": _node_text(value_node) if value_node else None,
    }


def _extract_c_preproc_function_def(node, config, src):
    name_node = node.child_by_field_name("name")
    value_node = node.child_by_field_name("value")
    params_node = node.child_by_field_name("parameters")
    params = []
    if params_node:
        for child in params_node.named_children:
            if child.is_named:
                params.append(_node_text(child))
    return {
        "type": "preproc_function_def",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "parameters": params,
        "value": _node_text(value_node) if value_node else None,
    }


def _extract_field_declaration(node):
    """Extract {name, type} from a C/C++ field_declaration."""
    decl = node.child_by_field_name("declarator")
    name = _c_cpp_name_from_declarator(decl) if decl else None
    type_node = node.child_by_field_name("type")
    field = {"name": name or "", "type": _node_text(type_node) if type_node else None}
    # Check for bitfield
    bitfield = node.child_by_field_name("bitfield_clause")
    if bitfield:
        field["bit_width"] = _node_text(bitfield)
    return field


# ── C++ extractors (in addition to C) ────────────────────────────────────

def _extract_cpp_class(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    children = _container_body_children(body, config, src) if body else []

    result = {
        "type": "class_specifier",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "is_struct": node.type == "struct_specifier",
    }
    bases = _class_bases(node)
    if bases:
        result["bases"] = bases
    if children:
        result["children"] = children
    return result


def _extract_cpp_namespace(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    children = _container_body_children(body, config, src) if body else []

    result = {
        "type": "namespace_definition",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if children:
        result["children"] = children
    return result


def _extract_cpp_template(node, config, src):
    """Template declaration — wrap inner declaration as child."""
    params_node = node.child_by_field_name("parameters")
    template_params = []
    if params_node:
        for child in params_node.named_children:
            if child.type == "template_parameter":
                template_params.append(_node_text(child))

    # Find the actual declaration inside the template
    children = []
    for child in node.named_children:
        if child.type != "template_parameter_list":
            sub = _extract_single_node(child, config, src)
            if sub:
                children.append(sub)

    result = {
        "type": "template_declaration",
        "name": "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "template_parameters": template_params,
    }
    if children:
        result["children"] = children
    return result


def _extract_cpp_alias(node, config, src):
    name_node = node.child_by_field_name("name")
    type_node = node.child_by_field_name("type")
    return {
        "type": "alias_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "underlying_type": _node_text(type_node) if type_node else None,
    }


def _extract_cpp_concept(node, config, src):
    name_node = node.child_by_field_name("name")
    return {
        "type": "concept_definition",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }


# ── Go extractors ────────────────────────────────────────────────────────

def _extract_go_function(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    params_node = node.child_by_field_name("parameters")
    result_node = node.child_by_field_name("result")

    params = _go_parameters(params_node)
    return_type = _node_text(result_node) if result_node else None

    result = {
        "type": "function_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(body) if body else _end_line(node),
        "signature": _go_signature(node, is_method=False),
    }
    if params:
        result["parameters"] = params
    if return_type:
        result["return_type"] = return_type
    return result


def _extract_go_method(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    receiver_node = node.child_by_field_name("receiver")
    params_node = node.child_by_field_name("parameters")
    result_node = node.child_by_field_name("result")

    receiver = None
    if receiver_node:
        for child in receiver_node.named_children:
            if child.type == "parameter_declaration":
                recv_name = child.child_by_field_name("name")
                recv_type = child.child_by_field_name("type")
                receiver = {
                    "name": _node_text(recv_name) if recv_name else "",
                    "type": _node_text(recv_type) if recv_type else "",
                }

    params = _go_parameters(params_node)
    return_type = _node_text(result_node) if result_node else None

    result = {
        "type": "method_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(body) if body else _end_line(node),
        "signature": _go_signature(node, is_method=True),
    }
    if receiver:
        result["receiver"] = receiver
    if params:
        result["parameters"] = params
    if return_type:
        result["return_type"] = return_type
    return result


def _extract_go_type(node, config, src):
    """Go type_declaration — wraps type_spec or type_alias."""
    # Collect all type_spec and type_alias children
    structures = []
    for child in node.named_children:
        if child.type == "type_spec":
            spec = _extract_go_type_spec(child, config, src)
            if spec:
                structures.append(spec)
        elif child.type == "type_alias":
            spec = _extract_go_type_alias(child, config, src)
            if spec:
                structures.append(spec)
    return structures


def _extract_go_type_spec(node, config, src):
    """Go type_spec — struct, interface, or simple type."""
    name_node = node.child_by_field_name("name")
    type_node = node.child_by_field_name("type")
    name = _node_text(name_node) if name_node else ""

    if type_node is None:
        return {
            "type": "type_declaration",
            "name": name,
            "start_line": _line(node),
            "end_line": _end_line(node),
        }

    kind = "alias"
    fields = None
    methods = None

    if type_node.type == "struct_type":
        kind = "struct"
        fields = _go_struct_fields(type_node)
    elif type_node.type == "interface_type":
        kind = "interface"
        methods = _go_interface_methods(type_node)
    else:
        kind = "alias"
        # Simple type alias: `type Foo int`
        pass

    result = {
        "type": "type_declaration",
        "name": name,
        "start_line": _line(node),
        "end_line": _end_line(node),
        "kind": kind,
    }
    if type_node.type == "struct_type":
        result["end_line"] = _end_line(type_node)
    elif type_node.type == "interface_type":
        result["end_line"] = _end_line(type_node)

    if kind == "alias" and type_node and type_node.type not in ("struct_type", "interface_type"):
        result["underlying_type"] = _node_text(type_node)
    if fields:
        result["fields"] = fields
    if methods:
        result["methods"] = methods
    return result


def _extract_go_type_alias(node, config, src):
    """Go type_alias — `type Foo = Bar`."""
    name_node = node.child_by_field_name("name")
    type_node = node.child_by_field_name("type")
    return {
        "type": "type_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
        "kind": "alias",
        "underlying_type": _node_text(type_node) if type_node else None,
    }


def _extract_go_const(node, config, src):
    return _extract_go_var_const(node, config, src, "const_declaration")


def _extract_go_var(node, config, src):
    return _extract_go_var_const(node, config, src, "var_declaration")


def _extract_go_var_const(node, config, src, decl_type):
    """Shared extraction for Go const/var declarations."""
    specs = []
    for child in node.named_children:
        if child.type in ("var_spec", "const_spec"):
            for spec_child in child.named_children:
                if spec_child.type == "identifier":
                    specs.append({"name": _node_text(spec_child)})
    result = {
        "type": decl_type,
        "name": "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if specs:
        result["specs"] = specs
    return result


def _go_parameters(params_node):
    params = []
    if params_node is None:
        return params
    for child in params_node.named_children:
        if child.type == "parameter_declaration":
            name_node = child.child_by_field_name("name")
            type_node = child.child_by_field_name("type")
            params.append({
                "name": _node_text(name_node) if name_node else "",
                "type": _node_text(type_node) if type_node else "",
            })
    return params


def _go_struct_fields(struct_type_node):
    fields = []
    # field_declaration_list is a named child, not a named field
    body = None
    for child in struct_type_node.named_children:
        if child.type == "field_declaration_list":
            body = child
            break
    if body is None:
        return fields
    for child in body.named_children:
        if child.type == "field_declaration":
            name_node = child.child_by_field_name("name")
            type_node = child.child_by_field_name("type")
            tag_node = child.child_by_field_name("tag")
            field = {
                "name": _node_text(name_node) if name_node else "",
                "type": _node_text(type_node) if type_node else "",
            }
            if tag_node:
                field["tag"] = _node_text(tag_node)
            fields.append(field)
    return fields


def _go_interface_methods(interface_type_node):
    methods = []
    body = None
    for child in interface_type_node.named_children:
        if child.type in ("field_declaration_list", "interface_body"):
            body = child
            break
    if body is None:
        # interface_type has named children like method_elem directly
        body = interface_type_node
    for child in body.named_children:
        if child.type == "method_elem":
            name_node = child.child_by_field_name("name")
            methods.append({
                "name": _node_text(name_node) if name_node else "",
                "signature": _node_text(child),
            })
    return methods


def _go_signature(node, is_method):
    """Build a Go function/method signature string."""
    name_node = node.child_by_field_name("name")
    name = _node_text(name_node) if name_node else ""
    params_node = node.child_by_field_name("parameters")
    result_node = node.child_by_field_name("result")

    sig = ""
    if is_method:
        recv_node = node.child_by_field_name("receiver")
        if recv_node:
            sig += "(" + _node_text(recv_node) + ") "
    sig += name or ""
    sig += "("
    if params_node:
        param_strs = []
        for child in params_node.named_children:
            if child.type == "parameter_declaration":
                param_strs.append(_node_text(child))
        sig += ", ".join(param_strs)
    sig += ")"
    if result_node:
        sig += " " + _node_text(result_node)
    return sig


# ── Python extractors ────────────────────────────────────────────────────

def _extract_py_function(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    params_node = node.child_by_field_name("parameters")
    return_type_node = node.child_by_field_name("return_type")

    # Check for async
    is_async = False
    for child in node.children:
        if child.type == "async":
            is_async = True
            break

    # Decorators (handled by decorated_definition unwrapping, but check directly too)
    decorators = []

    params = _python_parameters(params_node)

    result = {
        "type": "function_definition",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(body) if body else _end_line(node),
    }
    if is_async:
        result["is_async"] = True
    if decorators:
        result["decorators"] = decorators
    if params:
        result["parameters"] = params
    if return_type_node:
        result["return_type"] = _node_text(return_type_node)
    return result


def _extract_py_class(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    bases_node = node.child_by_field_name("superclasses")

    bases = []
    if bases_node:
        for child in bases_node.named_children:
            if child.is_named:
                bases.append(_node_text(child))

    children = _container_body_children(body, config, src) if body else []

    result = {
        "type": "class_definition",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if bases:
        result["bases"] = bases
    if children:
        result["children"] = children
    return result


def _extract_py_decorated(node, config, src):
    """Unwrap decorated_definition → emit the underlying function/class with decorators."""
    definition_node = node.child_by_field_name("definition")
    if definition_node is None:
        return None

    # Collect decorator strings
    decorators = []
    for child in node.named_children:
        if child.type in ("decorator", "decorator_call"):
            decorators.append(_node_text(child))

    inner = _extract_single_node(definition_node, config, src)
    if inner and decorators:
        inner["decorators"] = decorators
    return inner


def _python_parameters(params_node):
    params = []
    if params_node is None:
        return params
    for child in params_node.named_children:
        if child.type in ("identifier", "typed_parameter", "default_parameter",
                          "typed_default_parameter", "list_splat_pattern",
                          "dictionary_splat_pattern"):
            param = _python_param(child)
            if param:
                params.append(param)
    return params


def _python_param(node):
    """Extract a single Python parameter."""
    if node.type == "identifier":
        return {"name": _node_text(node)}
    if node.type in ("typed_parameter", "typed_default_parameter"):
        name_node = node.child_by_field_name("name")
        type_node = node.child_by_field_name("type")
        default_node = node.child_by_field_name("default_value")
        param = {"name": _node_text(name_node) if name_node else ""}
        if type_node:
            param["type_annotation"] = _node_text(type_node)
        if default_node:
            param["default"] = _node_text(default_node)
        return param
    if node.type == "default_parameter":
        name_node = node.child_by_field_name("name")
        default_node = node.child_by_field_name("default_value")
        param = {"name": _node_text(name_node) if name_node else ""}
        if default_node:
            param["default"] = _node_text(default_node)
        return param
    if node.type == "list_splat_pattern":
        inner = node.child_by_field_name("pattern")
        return {"name": "*" + _node_text(inner) if inner else "*"}
    if node.type == "dictionary_splat_pattern":
        inner = node.child_by_field_name("pattern")
        return {"name": "**" + _node_text(inner) if inner else "**"}
    return {"name": _node_text(node)}


# ── Java extractors ──────────────────────────────────────────────────────

def _extract_java_class(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")

    bases = _java_bases(node)
    interfaces = _java_interfaces(node)
    modifiers = _java_modifiers(node)

    children = _container_body_children(body, config, src) if body else []

    result = {
        "type": "class_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if bases:
        result["bases"] = bases
    if interfaces:
        result["interfaces"] = interfaces
    if modifiers:
        result["modifiers"] = modifiers
    if children:
        result["children"] = children
    return result


def _extract_java_interface(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")

    bases = _java_bases(node)
    modifiers = _java_modifiers(node)

    children = _container_body_children(body, config, src) if body else []

    result = {
        "type": "interface_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if bases:
        result["bases"] = bases
    if modifiers:
        result["modifiers"] = modifiers
    if children:
        result["children"] = children
    return result


def _extract_java_method(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    params_node = node.child_by_field_name("parameters")
    type_node = node.child_by_field_name("type")
    modifiers = _java_modifiers(node)

    params = _java_parameters(params_node)

    result = {
        "type": "method_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(body) if body else _end_line(node),
    }
    if type_node:
        result["return_type"] = _node_text(type_node)
    if params:
        result["parameters"] = params
    if modifiers:
        result["modifiers"] = modifiers
    return result


def _extract_java_constructor(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    params_node = node.child_by_field_name("parameters")
    modifiers = _java_modifiers(node)
    params = _java_parameters(params_node)

    result = {
        "type": "constructor_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(body) if body else _end_line(node),
    }
    if params:
        result["parameters"] = params
    if modifiers:
        result["modifiers"] = modifiers
    return result


def _extract_java_field(node, config, src):
    decl = node.child_by_field_name("declarator")
    type_node = node.child_by_field_name("type")
    modifiers = _java_modifiers(node)

    name = ""
    if decl:
        # variable_declarator → identifier
        for child in decl.children:
            if child.type == "variable_declarator":
                name_node = child.child_by_field_name("name")
                if name_node:
                    name = _node_text(name_node)
                break
            elif child.type == "identifier":
                name = _node_text(child)

    result = {
        "type": "field_declaration",
        "name": name,
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if type_node:
        result["field_type"] = _node_text(type_node)
    if modifiers:
        result["modifiers"] = modifiers
    return result


def _extract_java_enum(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    interfaces = _java_interfaces(node)
    modifiers = _java_modifiers(node)

    children = _container_body_children(body, config, src) if body else []

    # Enum constants are in the body as 'enum_constant' nodes
    constants = []
    if body:
        for child in body.named_children:
            if child.type == "enum_constant":
                const_name = _child_text(child, "name")
                const_args = []
                args_node = child.child_by_field_name("arguments")
                if args_node:
                    for a in args_node.named_children:
                        const_args.append(_node_text(a))
                constants.append({"name": const_name or "",
                                  "arguments": const_args if const_args else None})

    result = {
        "type": "enum_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if interfaces:
        result["interfaces"] = interfaces
    if modifiers:
        result["modifiers"] = modifiers
    if constants:
        result["constants"] = constants
    if children:
        result["children"] = children
    return result


def _extract_java_record(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    params_node = node.child_by_field_name("parameters")
    interfaces = _java_interfaces(node)

    params = _java_parameters(params_node)
    children = _container_body_children(body, config, src) if body else []

    result = {
        "type": "record_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if params:
        result["parameters"] = params
    if interfaces:
        result["interfaces"] = interfaces
    if children:
        result["children"] = children
    return result


def _extract_java_annotation_type(node, config, src):
    name_node = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    modifiers = _java_modifiers(node)
    children = _container_body_children(body, config, src) if body else []

    result = {
        "type": "annotation_type_declaration",
        "name": _node_text(name_node) if name_node else "",
        "start_line": _line(node),
        "end_line": _end_line(node),
    }
    if modifiers:
        result["modifiers"] = modifiers
    if children:
        result["children"] = children
    return result


def _java_parameters(params_node):
    params = []
    if params_node is None:
        return params
    for child in params_node.named_children:
        if child.type == "formal_parameter":
            name_node = child.child_by_field_name("name")
            type_node = child.child_by_field_name("type")
            params.append({
                "name": _node_text(name_node) if name_node else "",
                "type": _node_text(type_node) if type_node else "",
            })
        elif child.type == "spread_parameter":
            name_node = child.child_by_field_name("name")
            type_node = child.child_by_field_name("type")
            params.append({
                "name": "..." + (_node_text(name_node) if name_node else ""),
                "type": _node_text(type_node) if type_node else "",
            })
    return params


def _java_modifiers(node):
    """Collect access and other modifiers."""
    mods = []
    modifier_types = {"public", "protected", "private", "static", "final",
                      "abstract", "synchronized", "native", "strictfp",
                      "transient", "volatile", "default"}
    for child in node.children:
        if child.type in modifier_types:
            mods.append(child.type)
    return mods if mods else None


def _java_bases(node):
    """Extract base class from extends clause."""
    bases = []
    for child in node.children:
        if child.type == "superclass":
            for sub in child.named_children:
                if sub.is_named:
                    bases.append(_node_text(sub))
    return bases if bases else None


def _java_interfaces(node):
    """Extract implemented interfaces from implements clause."""
    interfaces = []
    for child in node.children:
        if child.type == "super_interfaces":
            for sub in child.named_children:
                if sub.type == "type_list":
                    for t in sub.named_children:
                        if t.is_named:
                            interfaces.append(_node_text(t))
    return interfaces if interfaces else None


# ── LANGUAGE_CONFIG ──────────────────────────────────────────────────────

LANGUAGE_CONFIG = {
    "c": {
        "grammar_package": "tree_sitter_c",
        "extensions": [".c", ".h"],
        "file_node_type": "translation_unit",
        "structure_types": {
            "function_definition": _extract_c_function,
            "struct_specifier": _extract_c_struct,
            "union_specifier": _extract_c_union,
            "enum_specifier": _extract_c_enum,
            "type_definition": _extract_c_typedef,
            "declaration": _extract_c_declaration,
            "preproc_def": _extract_c_preproc_def,
            "preproc_function_def": _extract_c_preproc_function_def,
        },
        "container_types": {"struct_specifier", "union_specifier", "enum_specifier"},
    },
    "cpp": {
        "grammar_package": "tree_sitter_cpp",
        "extensions": [".cpp", ".cxx", ".cc", ".hpp", ".hxx", ".hh", ".c++"],
        "file_node_type": "translation_unit",
        "structure_types": {
            "function_definition": _extract_c_function,
            "struct_specifier": _extract_cpp_class,
            "union_specifier": _extract_c_union,
            "enum_specifier": _extract_c_enum,
            "type_definition": _extract_c_typedef,
            "declaration": _extract_c_declaration,
            "preproc_def": _extract_c_preproc_def,
            "preproc_function_def": _extract_c_preproc_function_def,
            "class_specifier": _extract_cpp_class,
            "namespace_definition": _extract_cpp_namespace,
            "template_declaration": _extract_cpp_template,
            "alias_declaration": _extract_cpp_alias,
            "concept_definition": _extract_cpp_concept,
        },
        "container_types": {
            "class_specifier", "struct_specifier", "union_specifier",
            "enum_specifier", "namespace_definition",
        },
    },
    "go": {
        "grammar_package": "tree_sitter_go",
        "extensions": [".go"],
        "file_node_type": "source_file",
        "structure_types": {
            "function_declaration": _extract_go_function,
            "method_declaration": _extract_go_method,
            "const_declaration": _extract_go_const,
            "var_declaration": _extract_go_var,
        },
        "container_types": set(),
        # Go has special handling: type_declaration is expanded inside _extract_structures
        "special_handlers": {
            "type_declaration": _extract_go_type,
        },
    },
    "python": {
        "grammar_package": "tree_sitter_python",
        "extensions": [".py", ".pyi"],
        "file_node_type": "module",
        "structure_types": {
            "function_definition": _extract_py_function,
            "class_definition": _extract_py_class,
            "decorated_definition": _extract_py_decorated,
        },
        "container_types": {"class_definition", "function_definition"},
    },
    "java": {
        "grammar_package": "tree_sitter_java",
        "extensions": [".java"],
        "file_node_type": "program",
        "structure_types": {
            "class_declaration": _extract_java_class,
            "interface_declaration": _extract_java_interface,
            "enum_declaration": _extract_java_enum,
            "record_declaration": _extract_java_record,
            "annotation_type_declaration": _extract_java_annotation_type,
            "method_declaration": _extract_java_method,
            "constructor_declaration": _extract_java_constructor,
            "field_declaration": _extract_java_field,
        },
        "container_types": {
            "class_declaration", "interface_declaration", "enum_declaration",
            "record_declaration", "annotation_type_declaration",
        },
    },
}


# ── TreeSitterSummarizer ─────────────────────────────────────────────────

class TreeSitterSummarizer:
    """Multi-language source code structure summarizer using tree-sitter."""

    def __init__(self, language="c"):
        if language not in LANGUAGE_CONFIG:
            raise ValueError(
                f"Unsupported language: {language}. "
                f"Available: {list(LANGUAGE_CONFIG.keys())}"
            )
        self.language = language
        self.config = LANGUAGE_CONFIG[language]

        # Dynamically load the grammar
        pkg_name = self.config["grammar_package"]
        grammar_module = __import__(pkg_name, fromlist=["language"])
        lang = Language(grammar_module.language())
        self.parser = Parser(lang)

    def _extract_structures(self, tree, source_bytes):
        """Walk the root node and collect top-level structures."""
        root = tree.root_node
        structures = []

        for child in root.children:
            struct = _extract_single_node(child, self.config, source_bytes)
            if struct is not None:
                if isinstance(struct, list):
                    structures.extend(struct)
                else:
                    structures.append(struct)

        # Handle special cases (Go type_declaration with multiple type_specs)
        special = self.config.get("special_handlers", {})
        for child in root.children:
            if child.type in special:
                result = special[child.type](child, self.config, source_bytes)
                if result:
                    if isinstance(result, list):
                        structures.extend(result)
                    else:
                        structures.append(result)

        return structures

    def summarize_file(self, file_path):
        """Parse a single file and return its structure list."""
        try:
            with open(file_path, "rb") as f:
                source_bytes = f.read()
        except (IOError, OSError) as e:
            logger.warning(f"Cannot read {file_path}: {e}")
            return []

        tree = self.parser.parse(source_bytes)
        return self._extract_structures(tree, source_bytes)

    def process(self, source_dir, output_json):
        """Process all source files in a directory and write JSON output.

        Args:
            source_dir: Absolute path to source directory.
            output_json: Path to output JSON file.
        """
        source_dir = os.path.abspath(source_dir)
        extensions = self.config["extensions"]
        result = {}

        file_count = 0
        for root, dirs, files in os.walk(source_dir):
            for filename in files:
                ext = os.path.splitext(filename)[1].lower()
                if ext not in extensions:
                    continue
                file_path = os.path.join(root, filename)
                abs_path = os.path.abspath(file_path)

                structures = self.summarize_file(abs_path)
                result[abs_path] = structures
                file_count += 1

                if structures:
                    logger.debug(f"  {abs_path}: {len(structures)} structures")

        logger.info(f"Processed {file_count} source files in {source_dir}")

        output_dir = os.path.dirname(output_json)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir)

        with open(output_json, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)

        logger.info(f"Summary written to {output_json}")


# ── Query functions ──────────────────────────────────────────────────────

def find_structure_by_line(data, file_path, line):
    """Return the innermost structure containing the given line.

    Args:
        data: The loaded JSON dict (file_path → [structures]).
        file_path: Absolute path to the source file.
        line: 1-based line number.

    Returns:
        The innermost matching structure dict, or None if no match.
    """
    structures = data.get(file_path)
    if not structures:
        return None

    return _find_deepest(structures, line)


def _find_deepest(structures, line):
    """Recursively search for the deepest structure containing `line`."""
    for s in structures:
        if s["start_line"] <= line <= s["end_line"]:
            children = s.get("children")
            if children:
                deeper = _find_deepest(children, line)
                if deeper:
                    return deeper
            return s
    return None


def find_structures_by_line(data, file_path, line):
    """Return the full ancestor chain from outermost to innermost for a line.

    Args:
        data: The loaded JSON dict (file_path → [structures]).
        file_path: Absolute path to the source file.
        line: 1-based line number.

    Returns:
        List of structures from outermost to innermost, or empty list.
    """
    structures = data.get(file_path)
    if not structures:
        return []

    chain = []
    _ancestor_chain(structures, line, chain)
    return chain


def _ancestor_chain(structures, line, chain):
    """Recursively build ancestor chain."""
    for s in structures:
        if s["start_line"] <= line <= s["end_line"]:
            chain.append(s)
            children = s.get("children")
            if children:
                _ancestor_chain(children, line, chain)
            return True
    return False


def detect_language(source_dir):
    """Detect the most likely language from file extensions in a directory.

    Args:
        source_dir: Absolute path to source directory.

    Returns:
        Language string (e.g., 'c', 'cpp', 'go', 'python', 'java') or 'c' default.
    """
    counts = {}
    extensions_to_lang = {}
    for lang, config in LANGUAGE_CONFIG.items():
        for ext in config["extensions"]:
            extensions_to_lang[ext] = lang

    sample_limit = 200
    checked = 0

    for root, dirs, files in os.walk(source_dir):
        for filename in files:
            if checked >= sample_limit:
                break
            ext = os.path.splitext(filename)[1].lower()
            lang = extensions_to_lang.get(ext)
            if lang:
                counts[lang] = counts.get(lang, 0) + 1
            checked += 1
        if checked >= sample_limit:
            break

    if not counts:
        return "c"  # default

    return max(counts, key=counts.get)
