"""One read path for the UI, assistant tools and server-side action revalidation."""

from app.services.ontology_match import match
from app.services.ontology_sets import Graph, object_set, trace


async def calculate(db, user, body):
    graph = await Graph.open(db, user, body.as_of)
    return graph, await evaluate_request(graph, body)


async def evaluate_request(graph, body):
    graph.warnings = []
    roots = list(dict.fromkeys([await graph.locate(loc) for loc in body.roots]))
    if body.kind == "set":
        result = await object_set(graph, roots, body)
    elif body.kind == "trace":
        result = await trace(graph, roots)
    else:
        result = await match(graph, roots[0], body)
    result["roots"] = [node.ref() for node in roots]
    return result
