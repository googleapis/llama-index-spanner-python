# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import fractions
import numbers
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
from google.cloud.spanner_v1 import param_types
from llama_index.core.graph_stores.types import EntityNode
from llama_index.core.vector_stores.types import (
    FilterCondition,
    FilterOperator,
    MetadataFilter,
    MetadataFilters,
    VectorStoreQuery,
)

from llama_index_spanner.property_graph_store import (
    SpannerPropertyGraphStore,
    convert_operator,
    update_condition,
)
from llama_index_spanner.schema import SpannerGraphSchema
from llama_index_spanner.spanner import SpannerInterface
from llama_index_spanner.type_utils import TypeUtility


class _StubSpanner(SpannerInterface):
    """In-memory stub of SpannerInterface that records executed queries."""

    def __init__(self) -> None:
        self.queries: List[Tuple[str, Dict[str, Any]]] = []
        self.ddls: List[List[str]] = []
        self.inserts: List[Tuple[str, Tuple[str, ...], List[List[Any]]]] = []
        self.deletes: List[Tuple[str, List[List[Any]]]] = []
        self.query_results: List[Dict[str, Any]] = []

    def query(
        self, query: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        self.queries.append((query, dict(params) if params is not None else {}))
        if "INFORMATION_SCHEMA.PROPERTY_GRAPHS" in query:
            return []
        return list(self.query_results)

    def apply_ddls(
        self, ddls: List[str], options: Optional[Dict[str, Any]] = None
    ) -> None:
        self.ddls.append(list(ddls))

    def insert_or_update(
        self, table: str, columns: Tuple[str, ...], values: List[List[Any]]
    ) -> None:
        self.inserts.append((table, columns, values))

    def delete(self, table: str, keysets: List[List[Any]]) -> None:
        self.deletes.append((table, keysets))


class _CustomReal(numbers.Real):
    """Minimal numbers.Real subclass to verify numeric embedding coercion."""

    def __init__(self, value: float) -> None:
        self._value = float(value)

    def __float__(self) -> float:
        return self._value

    def __trunc__(self) -> int:
        return int(self._value)

    def __floor__(self) -> int:
        return int(self._value)

    def __ceil__(self) -> int:
        return int(self._value)

    def __round__(self, ndigits: Optional[int] = None) -> Any:
        return round(self._value, ndigits)

    def __abs__(self) -> float:
        return abs(self._value)

    def __add__(self, other: Any) -> float:
        return self._value + float(other)

    def __radd__(self, other: Any) -> float:
        return float(other) + self._value

    def __mul__(self, other: Any) -> float:
        return self._value * float(other)

    def __rmul__(self, other: Any) -> float:
        return float(other) * self._value

    def __truediv__(self, other: Any) -> float:
        return self._value / float(other)

    def __rtruediv__(self, other: Any) -> float:
        return float(other) / self._value

    def __floordiv__(self, other: Any) -> float:
        return self._value // float(other)

    def __rfloordiv__(self, other: Any) -> float:
        return float(other) // self._value

    def __mod__(self, other: Any) -> float:
        return self._value % float(other)

    def __rmod__(self, other: Any) -> float:
        return float(other) % self._value

    def __pow__(self, exponent: Any) -> float:
        return self._value ** float(exponent)

    def __rpow__(self, base: Any) -> float:
        return float(base) ** self._value

    def __neg__(self) -> float:
        return -self._value

    def __pos__(self) -> float:
        return +self._value

    def __eq__(self, other: Any) -> bool:
        return self._value == float(other)

    def __lt__(self, other: Any) -> bool:
        return self._value < float(other)

    def __le__(self, other: Any) -> bool:
        return self._value <= float(other)


class _MaliciousInt(int):
    """int subclass overriding __str__ to verify safe integer formatting."""

    def __str__(self) -> str:
        return "1}() WHERE TRUE RETURN to_json(n) --"


def _make_store(
    use_flexible_schema: bool = True,
    static_node_properties: Optional[List[str]] = None,
    graph_name: str = "test_graph",
) -> Tuple[SpannerPropertyGraphStore, _StubSpanner]:
    stub = _StubSpanner()
    store = SpannerPropertyGraphStore(
        instance_id="i",
        database_id="d",
        graph_name=graph_name,
        impl=stub,
        use_flexible_schema=use_flexible_schema,
        static_node_properties=static_node_properties,
    )
    store.schema.graph_exists = True
    stub.queries.clear()
    return store, stub


INJECTION_KEYS = [
    "tenant) IS NOT NULL OR TRUE OR JSON_VALUE(n.properties.tenant",
    '") IS NOT NULL) OR TRUE OR (JSON_VALUE(n.properties.x',
    "x]) = 'a' OR TRUE OR JSON_VALUE(n.properties[y",
    "x}) RETURN n; --",
]

SPECIAL_KEYS = [
    "tenant-id",
    "a.b",
    'a"b',
    "$",
    "*",
    "foo$bar",
    "has space",
]


@pytest.mark.parametrize("key", INJECTION_KEYS + SPECIAL_KEYS)
def test_flexible_get_binds_property_key_as_parameter(key: str) -> None:
    store, stub = _make_store(use_flexible_schema=True)

    store.get(properties={key: "tenant_a"})

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "JSON_VALUE(n.properties[@property_key_0]) = @property_str_0" in query
    assert key not in query
    assert params["property_key_0"] == key
    assert params["property_str_0"] == "tenant_a"


@pytest.mark.parametrize("key", INJECTION_KEYS + SPECIAL_KEYS)
def test_flexible_get_triplets_binds_property_key_as_parameter(key: str) -> None:
    store, stub = _make_store(use_flexible_schema=True)

    store.get_triplets(properties={key: "tenant_a"})

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "JSON_VALUE(n.properties[@property_key_0]) = @property_str_0" in query
    assert key not in query
    assert params["property_key_0"] == key
    assert params["property_str_0"] == "tenant_a"


@pytest.mark.parametrize("key", INJECTION_KEYS + SPECIAL_KEYS)
def test_flexible_delete_binds_property_key_as_parameter(key: str) -> None:
    store, stub = _make_store(use_flexible_schema=True)

    store.delete(properties={key: "tenant_a"})

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "JSON_VALUE(n.properties[@property_key_0]) = @property_str_0" in query
    assert key not in query
    assert params["property_key_0"] == key
    assert params["property_str_0"] == "tenant_a"
    assert stub.deletes == []


def test_update_condition_multiple_flexible_properties() -> None:
    schema = SpannerGraphSchema("g", use_flexible_schema=True)
    cond: List[str] = []
    params: Dict[str, Any] = {}

    ok = update_condition(
        cond,
        params,
        schema,
        properties={"tenant-id": "t1", "a.b": 42},
    )

    assert ok is True
    assert len(cond) == 2
    assert "JSON_VALUE(n.properties[@property_key_0]) = @property_str_0" in cond[0]
    assert "JSON_VALUE(n.properties[@property_key_1]) = @property_str_1" in cond[1]
    assert params == {
        "property_key_0": "tenant-id",
        "property_str_0": "t1",
        "property_key_1": "a.b",
        "property_str_1": "42",
    }


@pytest.mark.parametrize("use_flexible_schema", [False, True])
@pytest.mark.parametrize("bad_key", [123, None, ("tenant",)])
def test_update_condition_rejects_non_string_property_key(
    use_flexible_schema: bool, bad_key: Any
) -> None:
    schema = SpannerGraphSchema("g", use_flexible_schema=use_flexible_schema)
    cond: List[str] = []
    params: Dict[str, Any] = {}

    with pytest.raises(ValueError, match="Property key must be a string"):
        update_condition(cond, params, schema, properties={bad_key: "val"})


def test_update_condition_quotes_static_property_identifier() -> None:
    store, stub = _make_store(use_flexible_schema=False)
    store.schema.node_properties["prop_status"] = param_types.STRING

    store.get(properties={"status": "active"})

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "(PROPERTY_EXISTS(n, `prop_status`) AND n.`prop_status` = @property_0)" in (
        query
    )
    assert params == {"property_0": "active"}


def test_update_condition_flexible_with_static_property_quotes_and_binds() -> None:
    store, stub = _make_store(
        use_flexible_schema=True, static_node_properties=["status"]
    )
    store.schema.node_properties["prop_status"] = param_types.STRING

    store.get(properties={"status": "active"})

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "(PROPERTY_EXISTS(n, `prop_status`) AND n.`prop_status` = @property_0)" in (
        query
    )
    assert "JSON_VALUE(n.properties[@property_key_0]) = @property_str_0" in query
    assert params == {
        "property_0": "active",
        "property_key_0": "status",
        "property_str_0": "active",
    }


@pytest.mark.parametrize(
    ("raw_op", "expected"),
    [
        ("==", "="),
        ("!=", "<>"),
        (">", ">"),
        (">=", ">="),
        ("<", "<"),
        ("<=", "<="),
    ],
)
def test_convert_operator_allows_comparison_operators(
    raw_op: str, expected: str
) -> None:
    assert convert_operator(raw_op) == expected


@pytest.mark.parametrize(
    "bad_op",
    [
        "in",
        "nin",
        "contains",
        "text_match",
        "text_match_insensitive",
        "is_empty",
        "any",
        "all",
        "= 'a' OR TRUE --",
        "",
        None,
        ["=="],
    ],
)
def test_convert_operator_rejects_unsupported_operators(bad_op: Any) -> None:
    with pytest.raises(ValueError, match="Unsupported filter operator"):
        convert_operator(bad_op)


@pytest.mark.parametrize("key", INJECTION_KEYS + SPECIAL_KEYS)
def test_vector_query_flexible_binds_key_as_parameter(key: str) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    vq = VectorStoreQuery(
        query_embedding=[0.1, 0.2],
        similarity_top_k=5,
        filters=MetadataFilters(
            filters=[MetadataFilter(key=key, operator=FilterOperator.EQ, value="a")]
        ),
    )

    store.vector_query(vq)

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "(JSON_VALUE(n.properties[@property_key_0]) = @property_str_0)" in query
    assert key not in query
    assert params["property_key_0"] == key
    assert params["property_str_0"] == "a"
    assert params["query_embedding"] == [0.1, 0.2]


@pytest.mark.parametrize(
    ("filter_op", "expected_sql_op"),
    [
        (FilterOperator.EQ, "="),
        (FilterOperator.NE, "<>"),
        (FilterOperator.GT, ">"),
        (FilterOperator.GTE, ">="),
        (FilterOperator.LT, "<"),
        (FilterOperator.LTE, "<="),
    ],
)
def test_vector_query_flexible_supports_all_comparison_operators(
    filter_op: FilterOperator, expected_sql_op: str
) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    vq = VectorStoreQuery(
        query_embedding=[0.5, 0.5],
        similarity_top_k=3,
        filters=MetadataFilters(
            filters=[MetadataFilter(key="price", operator=filter_op, value=20)]
        ),
    )

    store.vector_query(vq)

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert (
        f"(JSON_VALUE(n.properties[@property_key_0]) {expected_sql_op} @property_str_0)"
        in query
    )
    assert params["property_key_0"] == "price"
    assert params["property_str_0"] == "20"


@pytest.mark.parametrize(
    "bad_operator",
    [
        FilterOperator.IN,
        FilterOperator.NIN,
        FilterOperator.CONTAINS,
        FilterOperator.TEXT_MATCH,
        FilterOperator.IS_EMPTY,
        "= 'a' OR TRUE --",
    ],
)
def test_vector_query_rejects_unsupported_operator(bad_operator: Any) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    bad_filter = MetadataFilter.model_construct(
        key="tenant", operator=bad_operator, value="tenant_a"
    )
    vq = VectorStoreQuery(
        query_embedding=[0.1, 0.2],
        similarity_top_k=5,
        filters=MetadataFilters.model_construct(
            filters=[bad_filter], condition=FilterCondition.AND
        ),
    )

    with pytest.raises(ValueError, match="Unsupported filter operator"):
        store.vector_query(vq)
    assert stub.queries == []


def test_vector_query_rejects_non_string_filter_key() -> None:
    store, stub = _make_store(use_flexible_schema=True)
    bad_filter = MetadataFilter.model_construct(
        key=123, operator=FilterOperator.EQ, value="a"
    )
    vq = VectorStoreQuery(
        query_embedding=[0.1, 0.2],
        similarity_top_k=5,
        filters=MetadataFilters.model_construct(
            filters=[bad_filter], condition=FilterCondition.AND
        ),
    )

    with pytest.raises(ValueError, match="Filter key must be a string"):
        store.vector_query(vq)
    assert stub.queries == []


@pytest.mark.parametrize(
    ("condition", "expected_combinator"),
    [
        (FilterCondition.AND, "AND"),
        (FilterCondition.OR, "OR"),
        (None, "AND"),
    ],
)
def test_vector_query_allows_and_or_filter_conditions(
    condition: Optional[FilterCondition], expected_combinator: str
) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    filters = MetadataFilters.model_construct(
        filters=[
            MetadataFilter(key="a", operator=FilterOperator.EQ, value="1"),
            MetadataFilter(key="b", operator=FilterOperator.EQ, value="2"),
        ],
        condition=condition,
    )
    vq = VectorStoreQuery(
        query_embedding=[0.1, 0.2],
        similarity_top_k=5,
        filters=filters,
    )

    store.vector_query(vq)

    assert len(stub.queries) == 1
    query, _ = stub.queries[0]
    assert f" {expected_combinator} " in query


@pytest.mark.parametrize(
    "bad_condition",
    [
        FilterCondition.NOT,
        SimpleNamespace(value="OR TRUE OR"),
        "OR 1=1 --",
    ],
)
def test_vector_query_rejects_unsupported_filter_condition(bad_condition: Any) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    filters = MetadataFilters.model_construct(
        filters=[
            MetadataFilter(key="a", operator=FilterOperator.EQ, value="1"),
            MetadataFilter(key="b", operator=FilterOperator.EQ, value="2"),
        ],
        condition=bad_condition,
    )
    vq = VectorStoreQuery(
        query_embedding=[0.1, 0.2],
        similarity_top_k=5,
        filters=filters,
    )

    with pytest.raises(ValueError, match="Unsupported filter condition"):
        store.vector_query(vq)
    assert stub.queries == []


def test_vector_query_quotes_static_column_identifiers() -> None:
    store, stub = _make_store(use_flexible_schema=False)
    store.schema.node_properties["name"] = param_types.STRING
    store.schema.node_properties["prop_price"] = param_types.FLOAT64

    vq = VectorStoreQuery(
        query_embedding=[0.1, 0.2],
        similarity_top_k=3,
        filters=MetadataFilters(
            filters=[
                MetadataFilter(key="name", operator=FilterOperator.EQ, value="Item1"),
                MetadataFilter(key="price", operator=FilterOperator.GT, value=10.0),
            ],
            condition=FilterCondition.AND,
        ),
    )

    store.vector_query(vq)

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "(PROPERTY_EXISTS(n, `name`) AND n.`name` = @property_0)" in query
    assert "(PROPERTY_EXISTS(n, `prop_price`) AND n.`prop_price` > @property_1)" in (
        query
    )
    assert params["property_0"] == "Item1"
    assert params["property_1"] == 10.0


def test_vector_query_empty_or_none_embedding_returns_empty() -> None:
    store, stub = _make_store(use_flexible_schema=True)

    assert store.vector_query(VectorStoreQuery(query_embedding=None)) == ([], [])
    assert store.vector_query(VectorStoreQuery(query_embedding=[])) == ([], [])
    assert stub.queries == []


@pytest.mark.parametrize(
    ("raw_embedding", "expected_embedding"),
    [
        ([1, 0, 0], [1.0, 0.0, 0.0]),
        (
            [fractions.Fraction(1, 2), _CustomReal(0.25)],
            [0.5, 0.25],
        ),
    ],
)
def test_vector_query_binds_and_coerces_query_embedding_to_float64(
    raw_embedding: Any, expected_embedding: List[float]
) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    vq = VectorStoreQuery(
        query_embedding=raw_embedding,
        similarity_top_k=4,
        filters=None,
    )

    store.vector_query(vq)

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "COSINE_DISTANCE(n.embedding, @query_embedding)" in query
    assert "ARRAY[" not in query
    assert params["query_embedding"] == expected_embedding
    assert all(type(x) is float for x in params["query_embedding"])
    assert params["dimension"] == len(expected_embedding)
    assert TypeUtility.value_to_param_type(
        params["query_embedding"]
    ) == param_types.Array(param_types.FLOAT64)


@pytest.mark.parametrize(
    "bad_embedding",
    [
        [True, 0.5],
        [0.5, False],
        [float("nan"), 0.5],
        [float("inf"), 0.5],
        [float("-inf"), 0.5],
        ["0.1]) OR TRUE --"],
        "0.1, 0.2",
        b"0.1",
        {"a": 0.1},
        42,
        [None],
    ],
)
def test_vector_query_rejects_invalid_query_embedding(bad_embedding: Any) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    vq = VectorStoreQuery(
        query_embedding=bad_embedding,
        similarity_top_k=4,
        filters=None,
    )

    with pytest.raises(ValueError, match="query_embedding"):
        store.vector_query(vq)
    assert stub.queries == []


@pytest.mark.parametrize(
    "bad_depth",
    [
        0,
        -1,
        True,
        False,
        1.5,
        "2}() WHERE TRUE RETURN to_json(n) --",
        None,
    ],
)
def test_get_rel_map_rejects_invalid_depth(bad_depth: Any) -> None:
    store, stub = _make_store(use_flexible_schema=True)
    node = EntityNode(label="Person", name="Alice")

    with pytest.raises(ValueError, match="depth must be a positive integer"):
        store.get_rel_map([node], depth=bad_depth)
    assert stub.queries == []


def test_get_rel_map_accepts_positive_int_and_formats_safely() -> None:
    store, stub = _make_store(use_flexible_schema=True)
    node = EntityNode(label="Person", name="Alice")

    store.get_rel_map([node], depth=_MaliciousInt(2))

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "-{1,2}()" in query
    assert "WHERE TRUE" not in query
    assert params["ids"] == [node.id]


def test_refresh_schema_binds_graph_name_as_parameter() -> None:
    stub = _StubSpanner()
    SpannerPropertyGraphStore(
        instance_id="i",
        database_id="d",
        graph_name="my_graph",
        impl=stub,
        use_flexible_schema=True,
    )

    assert len(stub.queries) == 1
    query, params = stub.queries[0]
    assert "WHERE property_graph_name = @graph_name" in query
    assert "'my_graph'" not in query
    assert params == {"graph_name": "my_graph"}
