"""Image tools for providers with an explicitly enabled drawing capability."""

import asyncio
import base64
import uuid
from contextlib import ExitStack
from pathlib import Path

from astrbot.core.message.components import Image
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path


async def _image_file(uri):
    component = (
        Image.fromURL(uri)
        if uri.startswith(("http://", "https://"))
        else Image(file=uri)
    )
    return Path(await component.convert_to_file_path())


async def write_image(encoded):
    from io import BytesIO

    from PIL import Image as PILImage

    def save():
        raw = base64.b64decode(encoded, validate=True)
        with PILImage.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
            image.verify()
            suffix = image.format.lower()
        out = Path(get_astrbot_temp_path()) / f"aw-{uuid.uuid4().hex}.{suffix}"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        return str(out)

    return await asyncio.to_thread(save)


def image_generator(provider):
    """Use native capability first. Only an explicit API provider may use Images."""
    native = getattr(provider, "generate_image", None)
    if callable(native):
        return native
    cfg = getattr(provider, "provider_config", {})
    client = getattr(provider, "client", None)
    if cfg.get("type") not in {
        "openai_chat_completion",
        "openai_responses",
    } or not getattr(client, "images", None):
        return None
    model = cfg.get("image_model")
    if (
        model is None
        and str(getattr(client, "base_url", "")).rstrip("/")
        == "https://api.openai.com/v1"
    ):
        model = "gpt-image-1"
    if not isinstance(model, str) or not model.strip():
        return None

    async def generate(prompt, image_urls=None):
        if image_urls:
            with ExitStack() as opened:
                files = [
                    opened.enter_context((await _image_file(uri)).open("rb"))
                    for uri in image_urls[:8]
                ]
                result = await client.images.edit(
                    model=model, prompt=prompt, image=files, n=1
                )
        else:
            result = await client.images.generate(model=model, prompt=prompt, n=1)
        if result.data:
            item = result.data[0]
            if item.b64_json:
                return await write_image(item.b64_json)
            if item.url and item.url.startswith("https://"):
                return item.url
        raise RuntimeError("Image provider returned no image")

    return generate
