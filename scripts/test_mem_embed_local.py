"""Offline checks for the standalone local embedding runner and its padded planner."""
import io
import json
from types import SimpleNamespace

import numpy as np
import pytest

from memory import embed_local


class FakeModel:
    """Character tokenizer and deterministic vectors; never loads torch or a checkpoint."""

    def __init__(self, embedding_dim=1024):
        self.config = SimpleNamespace(
            document_prefix="document: ",
            boundary_marker="\n",
            query_prefix="query: ",
            embedding_dim=embedding_dim,
        )
        self.tokenizer = lambda text, **kwargs: {"input_ids": list(text)}
        self.document_batches = []
        self.query_batches = []

    def encode(self, pages, *, batch_size, normalize_embeddings):
        self.document_batches.append([list(page) for page in pages])
        return [self._rows(page) for page in pages]

    def encode_queries(self, pages, *, batch_size, normalize_embeddings):
        self.query_batches.append([list(page) for page in pages])
        return [self._rows(page) for page in pages]

    def _rows(self, page):
        width = self.config.embedding_dim
        return np.array([[1.0] + [0.0] * (width - 1) for _ in page], dtype=np.float32)


def test_standalone_space_is_its_own_and_width_comes_from_its_name():
    assert embed_local.LOCAL_SPACE == "pplx-local-ctx-1024"
    assert embed_local.LOCAL_DIMENSIONS == 1024
    assert embed_local.DEFAULT_DIMENSIONS == embed_local.LOCAL_DIMENSIONS
    from memory.spaces import LOCAL
    assert (embed_local.LOCAL_SPACE, embed_local.LOCAL_DIMENSIONS) == (LOCAL.name, LOCAL.dimensions)


def test_response_names_local_space_and_native_width():
    model = FakeModel()
    response = embed_local.handle_request(
        {"input_type": "document", "input": [["first", "second"]]},
        model=model, model_name=embed_local.DEFAULT_MODEL)
    assert response["space"] == "pplx-local-ctx-1024"
    assert response["dimensions"] == 1024
    assert response["model"] == embed_local.DEFAULT_MODEL
    assert [(row["document_index"], row["chunk_index"]) for row in response["data"]] == [
        (0, 0), (0, 1)]
    assert all(len(row["embedding"]) == 1024 for row in response["data"])


def test_wider_native_embedding_is_truncated_never_padded():
    model = FakeModel(embedding_dim=2048)
    response = embed_local.handle_request(
        {"input_type": "query", "input": ["one"]},
        model=model, model_name=embed_local.DEFAULT_MODEL)
    assert response["dimensions"] == 1024
    assert len(response["data"][0]["embedding"]) == 1024


@pytest.mark.parametrize("dimensions", [2048, 512, True])
def test_other_widths_are_refused(dimensions):
    with pytest.raises(ValueError):
        embed_local.handle_request(
            {"input_type": "query", "input": ["one"], "dimensions": dimensions},
            model=FakeModel(), model_name=embed_local.DEFAULT_MODEL)


def test_padded_plan_bounds_longest_times_count_not_true_lengths():
    lengths = [6000, 1, 1, 1, 3000]
    assert embed_local._plan_batches(lengths) == [[0], [1, 2, 3], [4]]
    # True lengths alone would have packed the long page with three short ones;
    # four padded rows of 6,000 tokens is what the plan must prevent.
    assert sum(lengths[:4]) <= 8192 < max(lengths[:4]) * 4
    for batch in embed_local._plan_batches(lengths):
        padded = max(lengths[index] for index in batch) * len(batch)
        assert padded <= 8192 or len(batch) == 1
    assert [index for batch in embed_local._plan_batches(lengths) for index in batch] == list(
        range(len(lengths)))


def test_oversize_item_stays_a_singleton_in_original_order():
    assert embed_local._plan_batches([9000, 10, 10]) == [[0], [1, 2]]
    assert embed_local._plan_batches([10, 9000, 10]) == [[0], [1], [2]]


def test_document_count_limit_is_preserved():
    assert embed_local._plan_batches([1] * 40) == [list(range(32)), list(range(32, 40))]


def test_document_batches_charge_padded_work_and_keep_original_indexes():
    model = FakeModel()
    documents = [["A" * 6000], ["b"], ["c"], ["d"], ["E" * 3000]]
    response = embed_local.handle_request(
        {"input_type": "document", "input": documents},
        model=model, model_name=embed_local.DEFAULT_MODEL)
    # The 6,000-token page is alone; three one-token pages share a forward pass.
    assert [len(batch) for batch in model.document_batches] == [1, 3, 1]
    assert [(row["document_index"], row["chunk_index"]) for row in response["data"]] == [
        (0, 0), (1, 0), (2, 0), (3, 0), (4, 0)]

    model = FakeModel()
    documents = [["A" * 3000, "B" * 3000], ["c"]]
    response = embed_local.handle_request(
        {"input_type": "document", "input": documents},
        model=model, model_name=embed_local.DEFAULT_MODEL)
    assert [(row["document_index"], row["chunk_index"]) for row in response["data"]] == [
        (0, 0), (0, 1), (1, 0)]


def test_query_batches_keep_original_indexes_and_padded_cost():
    model = FakeModel()
    queries = ["q" * 3000, "r", "s", "t", "u" * 3000]
    response = embed_local.handle_request(
        {"input_type": "query", "input": queries},
        model=model, model_name=embed_local.DEFAULT_MODEL)
    # A 3,007-token query and an 8-token one cost 6,014 padded tokens together;
    # the next short query would exceed 8,192, so it shares the following pass.
    assert [len(batch) for batch in model.query_batches] == [2, 2, 1]
    assert [row["index"] for row in response["data"]] == [0, 1, 2, 3, 4]
    assert response["space"] == "pplx-local-ctx-1024"


def test_serve_names_the_space_and_exposes_only_error_types():
    requests = [
        {"input_type": "document", "input": [["first"]]},
        {"input_type": "query", "input": ["one"]},
        {"input_type": "query", "dimensions": 2048, "input": ["bad width"]},
        {"input_type": "query", "input": ["still works"]},
    ]
    stream = io.StringIO("\n".join(json.dumps(request) for request in requests) + "\n")
    out, log = io.StringIO(), io.StringIO()
    embed_local.serve(stream, out, model=FakeModel(),
                      model_name=embed_local.DEFAULT_MODEL, log=log)
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [response["space"] for response in responses[:2]] == [
        "pplx-local-ctx-1024"] * 2
    assert [response["dimensions"] for response in responses[:2]] == [1024, 1024]
    assert responses[2] == {"error": {"type": "ValueError"}}
    assert responses[3]["data"] and responses[3]["space"] == "pplx-local-ctx-1024"
    assert "ValueError" in log.getvalue()
    assert "bad width" not in out.getvalue() + log.getvalue()
