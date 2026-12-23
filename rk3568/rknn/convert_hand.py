"""Convert the two OpenCV Zoo hand models for the RK3568 NPU."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import onnx
from rknn.api import RKNN


def require_success(result, action):
    if result not in (None, 0):
        raise RuntimeError(f"{action} failed: {result}")


def make_nchw_input(source, destination):
    """Fold the exported NHWC model's first transpose into its input signature."""
    model = onnx.load(source)
    graph = model.graph
    entry, = graph.input
    transpose = graph.node[0]
    permutation = next((list(attr.ints) for attr in transpose.attribute if attr.name == "perm"), None)
    if transpose.op_type != "Transpose" or list(transpose.input) != [entry.name] or permutation != [0, 3, 1, 2]:
        raise ValueError(f"{source.name} does not start with the expected NHWC to NCHW transpose")
    dimensions = entry.type.tensor_type.shape.dim
    original = [dim.dim_value for dim in dimensions]
    if len(original) != 4 or original[-1] != 3 or not all(original):
        raise ValueError(f"Unexpected input shape: {original}")
    for dim, axis in zip(dimensions, permutation):
        dim.dim_value = original[axis]
    transposed, = transpose.output
    for node in graph.node[1:]:
        for index, name in enumerate(node.input):
            if name == transposed:
                node.input[index] = entry.name
    for index in reversed(range(len(graph.value_info))):
        if graph.value_info[index].name == transposed:
            del graph.value_info[index]
    del graph.node[0]
    onnx.checker.check_model(model)
    onnx.save(model, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_dir", type=Path, help="directory containing palm.onnx and hand.onnx")
    args = parser.parse_args()
    for name in ("palm", "hand"):
        source = args.model_dir / f"{name}.onnx"
        output = args.model_dir / f"{name}-rk3568.rknn"
        if not source.is_file():
            parser.error(f"model is missing: {source}")
        with TemporaryDirectory() as temporary:
            nchw = Path(temporary) / f"{name}-nchw.onnx"
            make_nchw_input(source, nchw)
            model = RKNN(verbose=False)
            try:
                require_success(model.config(target_platform="rk3568", optimization_level=2,
                                             mean_values=[[0, 0, 0]], std_values=[[1, 1, 1]]), "configure RK3568")
                require_success(model.load_onnx(model=str(nchw)), f"load {nchw.name}")
                require_success(model.build(do_quantization=False), f"build {source.name}")
                require_success(model.export_rknn(str(output)), f"write {output.name}")
                print(f"Written {output} ({output.stat().st_size:,} bytes)", flush=True)
            finally:
                model.release()


if __name__ == "__main__":
    main()
