#!/usr/bin/env python3
"""Run one local parse with MinerU 4 and export the PDF packager's V1 mapping."""
import argparse
import importlib.metadata
import json
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--settings", type=Path, required=True)
    args = parser.parse_args()
    version = importlib.metadata.version("mineru")
    if not version.startswith("4."):
        raise RuntimeError(f"需要 MinerU 4.x，当前为 {version}")
    settings = json.loads(args.settings.read_text(encoding="utf-8"))
    # Each child has an isolated configuration and environment. Never inherit a
    # remote VLM address or a global config that could upload document content.
    for key in tuple(os.environ):
        if key.startswith("MINERU_"):
            os.environ.pop(key)
    # Models live in MinerU's own global home (~/.mineru/models), shared with
    # every other program on this Mac; this run only pins backend choices.
    config_path = args.output.parent / "mineru-config.json"
    config_path.write_text(json.dumps({"model": {
        "source": settings["model_source"],
        "small_backend": settings["small_backend"], "vlm": {
            "engine": settings["vlm_engine"], "server_url": "",
            "max_concurrency": settings["vlm_concurrency"],
        }}}), encoding="utf-8")
    os.environ["MINERU_CONFIG"] = str(config_path)
    for key, field in (("MINERU_PROCESSING_WINDOW_SIZE", "processing_window_size"),
                       ("MINERU_VIRTUAL_VRAM_SIZE", "virtual_vram_gb")):
        if settings[field]:
            os.environ[key] = str(settings[field])
    from mineru_observer import install_stage_observer
    install_stage_observer()
    from mineru.parser import parse
    from mineru.parser.writer import FileBasedDataWriter
    from mineru.render.content_list import render_content_list
    from mineru_strategy import choose_local_tier

    tier, strategy = choose_local_tier(args.source, settings["tier"])
    print(f"SONALORE_EFFECTIVE_TIER {tier}", flush=True)
    print(json.dumps({"requested_tier": settings["tier"], "effective_tier": tier,
                      "strategy": strategy}, ensure_ascii=False), flush=True)
    print(f"SonaLore MinerU {version} · tier={tier} · all pages", flush=True)
    print('SONALORE_STAGE parse', flush=True)
    try:
        result = parse(args.source, tier=tier, ocr_mode=settings["ocr_mode"],
                       image_analysis=settings["image_analysis"], page_range="all")
    except TypeError as exc:
        if settings["ocr_mode"] == "auto" and "private_ranges" in str(exc):
            print("SONALORE_NOTICE MinerU 4.0.10 auto 模式遇到原生文本层 private_ranges 兼容问题，自动切换 ocr 模式重试", flush=True)
            result = parse(args.source, tier=tier, ocr_mode="ocr",
                           image_analysis=settings["image_analysis"], page_range="all")
        else:
            raise
    args.output.mkdir(parents=True, exist_ok=True)
    print('SONALORE_STAGE save', flush=True)
    result.save(FileBasedDataWriter(str(args.output)))
    print('SONALORE_STAGE content_list', flush=True)
    content = render_content_list(result.middle_json)
    (args.output / "document_content_list.json").write_text(
        json.dumps(content, ensure_ascii=False), encoding="utf-8")
    print('SONALORE_STAGE done', flush=True)
    # llama.cpp/Metal worker threads can still hold a mutex while C++ static
    # destructors run at interpreter exit ("libc++abi ... recursive_mutex lock
    # failed"). Everything is written, so leave without running them.
    sys.stdout.flush(); sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
