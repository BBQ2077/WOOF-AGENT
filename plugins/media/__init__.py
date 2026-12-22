"""生成圖片、影片的工具：聊天模型呼叫 image_generate／video_generate，用設定的生成模型做，檔案存在 data/media。

對話直接選生成型模型時不走這裡（openai_compat 直接生成）；這裡是給一般聊天模型「順手生一張圖」用的。
"""
from __future__ import annotations

from pathlib import Path


def register(woof):
    from woof import media

    def pick(kind: str) -> dict | None:
        want = str(woof.settings.get(f"{kind}_model") or "")
        models = woof.config.get("models", [])
        if want:
            return next((m for m in models if m["id"] == want), None)
        for m in models:
            if media.kind_of(m) != kind:   # enabled=false 只是不放進聊天選單，生成型模型本來就不列在那裡
                continue
            pool = woof.keys(m.get("key_pool") or m.get("provider"))
            if pool.entries:
                return m
        return None

    def missing(kind: str) -> dict:
        return {"output": f"沒有可用的{media.KIND_LABEL[kind]}模型：到「設定 → 模型商」加一個，"
                          f"再到「設定 → 模型用途 → 生圖・生影片」選", "is_error": True}

    def keep(path: str, args: dict, tctx) -> str:
        """save_to：成品另存一份到指定位置（刪對話不會刪）；生成檔本身跟著對話。"""
        dest = str(args.get("save_to") or "").strip()
        if not dest:
            return "（存在這個對話的暫存，刪對話會一起刪；要留就用 save_to 存到專案資料夾）"
        try:
            return f"\n成品已存到：{media.save_to(path, dest, tctx.cwd)}"
        except OSError as e:
            return f"\n存到 {dest} 失敗：{e}"

    async def image_generate(args: dict, tctx) -> dict:
        m = pick("image")
        if not m:
            return missing("image")
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return {"output": "prompt 不能空白", "is_error": True}
        refs = []
        for p in args.get("images") or []:
            fp = Path(str(p))
            if not fp.is_absolute():
                fp = Path(tctx.cwd) / fp
            if not fp.is_file():
                return {"output": f"參考圖不存在：{fp}", "is_error": True}
            refs.append(str(fp))
        await tctx.output(f"用 {m.get('label', m['id'])} 生成圖片中…\n")
        r = await media.gen_image(woof, m, prompt, images=refs, size=str(args.get("size") or ""),
                                  ratio=str(args.get("ratio") or ""), session_id=tctx.session_id)
        adj = f"（{'；'.join(r['notes'])}）" if r.get("notes") else ""
        return {"output": f"已生成（{m.get('label', m['id'])}，{r['seconds']} 秒）{adj}：{r['path']}{keep(r['path'], args, tctx)}\n"
                          f"回覆使用者時寫上 MEDIA:{r['path']} 讓介面顯示這張圖。"}

    async def video_generate(args: dict, tctx) -> dict:
        m = pick("video")
        if not m:
            return missing("video")
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return {"output": "prompt 不能空白", "is_error": True}
        await tctx.output(f"用 {m.get('label', m['id'])} 生成影片中（通常 1–3 分鐘）…\n")

        async def prog(pct, st):
            await tctx.output(f"進度 {pct}%（{st}）\n")

        r = await media.gen_video(woof, m, prompt, seconds=args.get("seconds"), aspect=str(args.get("aspect_ratio") or ""),
                                  resolution=str(args.get("resolution") or ""), progress=prog, session_id=tctx.session_id)
        adj = f"（{'；'.join(r['notes'])}）" if r.get("notes") else ""
        return {"output": f"已生成影片（{m.get('label', m['id'])}，{r['video_seconds']} 秒長）{adj}：{r['path']}{keep(r['path'], args, tctx)}\n"
                          f"回覆使用者時寫上 MEDIA:{r['path']} 讓介面顯示這段影片。"}

    def label(kind: str) -> str:
        m = pick(kind)
        return str(m.get("label") or m["id"]) if m else ""

    media.GEN_LABEL = label   # 設定變更（loop.settings_note）用：中途換了生成模型就在訊息後面補一句

    def who(kind: str) -> str:
        """說明裡寫出實際負責生成的模型，免得對話模型以為是自己在畫。"""
        m = pick(kind)
        return (f"由生成模型 {m.get('label', m['id'])} 產生，不是你這個對話模型；你只負責寫 prompt。" if m
                else f"目前沒有可用的{media.KIND_LABEL[kind]}模型。")

    woof.add_tool(
        "image_generate",
        lambda: "生成圖片（給 images 就是圖生圖或多圖合成），" + who("image") + "prompt 寫清主體、場景、風格、光線、構圖。"
        "回覆時寫 MEDIA:<路徑> 讓使用者看到。",
        {"type": "object", "properties": {
            "prompt": {"type": "string", "description": "畫面描述"},
            "ratio": {"type": "string", "description": "長寬比，如 16:9；不填用預設"},
            "size": {"type": "string", "description": "解析度，如 1K、2K；不填用預設"},
            "images": {"type": "array", "items": {"type": "string"}, "description": "參考圖本機路徑"},
            "save_to": {"type": "string", "description": "成品存到哪（資料夾或檔名）；不填只放對話暫存，刪對話會一起刪"},
        }, "required": ["prompt"]},
        image_generate,
    )
    woof.add_tool(
        "video_generate",
        lambda: "生成短影片，" + who("video") + "要等 1～3 分鐘，使用者明確要影片才用。回覆時寫 MEDIA:<路徑>。",
        {"type": "object", "properties": {
            "prompt": {"type": "string", "description": "畫面、動作、鏡頭、光線"},
            "seconds": {"type": "integer", "description": "秒數；不填用預設"},
            "aspect_ratio": {"type": "string", "description": "如 16:9、9:16；不填用預設"},
            "resolution": {"type": "string", "description": "如 720p；不填用預設"},
            "save_to": {"type": "string", "description": "成品存到哪（資料夾或檔名）；不填只放對話暫存，刪對話會一起刪"},
        }, "required": ["prompt"]},
        video_generate,
    )

    from woof import codex_image
    from woof.loader import REG

    async def image_generate_gpt(args, ctx):
        from woof.agent.loop import tool_enabled

        def gpt_enabled() -> bool:
            tool = REG.tools.get("image_generate_gpt")
            return bool(tool and tool.plugin == "media" and tool_enabled(tool.name, ctx.turn, live=True))

        refs = args.get("images") or []
        refs = [str(Path(ctx.cwd) / str(p)) for p in ([refs] if isinstance(refs, str) else refs)]
        await ctx.output("正在用 GPT Image 生圖（可能需要幾分鐘）…\n")
        try:
            root_sid = getattr(getattr(ctx, "turn", None), "root_session_id", None) or ctx.session_id
            path = await codex_image.generate(args.get("prompt"), session_id=ctx.session_id,
                                              size=args.get("size", "auto"), quality=args.get("quality", "auto"),
                                              still_enabled=gpt_enabled, quota_session_id=root_sid, images=refs)
        except codex_image.ImageGenerationError as exc:
            return {"output": str(exc), "is_error": True}
        return {"output": f"GPT 生圖完成：{path}\n回覆時寫 MEDIA:{path} 讓介面顯示這張圖。"}

    woof.add_tool(
        "image_generate_gpt",
        "image_generate2-GPT（GPT Image）：用已連接的 ChatGPT／Codex 訂閱授權生成一張圖，可能消耗額度。"
        "給 images 就是附參考圖：改圖、多圖合成、維持同一個角色或畫風。參考圖會多花額度，需要時才附，通常一張就夠。"
        "使用者指名 GPT 生圖時使用；一般生圖用 image_generate。多張互不依賴的圖，在同一回合並行呼叫，每張一次。"
        "完成時用 MEDIA:<路徑> 顯示。",
        {"type": "object", "properties": {
            "prompt": {"type": "string", "description": "畫面描述"},
            "images": {"type": "array", "items": {"type": "string"},
                       "description": "參考圖本機路徑，預設最多 2 張（使用者可調）；prompt 寫清楚每張的用途、要改什麼、要保留什麼"},
            "size": {"type": "string", "enum": list(codex_image.SIZES), "description": "尺寸；預設 auto"},
            "quality": {"type": "string", "enum": list(codex_image.QUALITIES), "description": "畫質；預設 auto"},
        }, "required": ["prompt"], "additionalProperties": False},
        image_generate_gpt,
    )
