"""在线模型 provider：OpenAI 兼容的视觉识别接口。

启用后所有文字识别都交给在线模型，本地模型只负责“文字在什么位置”（检测），不再参与认字；
没有配置在线模型时退回纯本地识别。

边界：
1. 默认关闭，只有用户在「在线模型」里填好地址 / 模型 / Key 并勾选启用才会联网；
2. Key 只保存在本机 userdata/settings.json，直连用户自己填写的服务商，不经过任何中转；
3. 调用失败时不退回本地模型，本屏该批结果为空（按用户的“不要兜底”要求）；
4. 一张屏的文字块会拼成竖图批量发送，减少请求次数。
"""

import base64
import io
import json
import re
import threading
import time
import urllib.error
import urllib.request

BATCH_SIZE = 8

PROMPT = ("下面是一张竖图，从上到下依次排列着 {n} 段互不相关的文字，段与段之间是白色间隔。"
          "这些文字来自《星际战甲》物品卡片（可能包含名称、数量、最高等级、无等级、"
          "完整、优良、无瑕、光辉等）。请逐字照抄每一段文字，不要翻译、不要概括、"
          "不要补全、不要改错别字。按从上到下顺序输出一个 JSON 数组，长度必须正好是 {n}，"
          "每个元素是该段文字（没有文字就输出空字符串）。只输出 JSON 数组，不要输出任何解释。")

SCREEN_PROMPT = ("这是一张《星际战甲》游戏界面截图（仓库或配备页）。请按从上到下、从左到右的顺序，"
                 "逐行照抄画面里卡片上的所有文字，包括物品名称、右上角数量、最高等级、无等级、"
                 "完整、优良、无瑕、光辉等字样。不要翻译、不要概括、不要补全、不要改错别字。"
                 "用 JSON 数组返回，长度必须正好是 {n} 行；没有文字的条目用空字符串。"
                 "不要把相邻两行合并成一条，不要输出任何解释。")

CLOUD_SCORE = 0.90


class CloudOcr:
    def __init__(self, settings):
        self.settings = settings
        self._lock = threading.Lock()
        self.last_error = ""
        self.last_ms = 0.0

    # ---------- 配置 ----------
    def enabled(self):
        return bool(self.settings.get("cloud_enabled", False))

    def _base_url(self):
        return str(self.settings.get("cloud_base_url") or "").strip().rstrip("/")

    def _model(self):
        return str(self.settings.get("cloud_model") or "").strip()

    def _api_key(self):
        return str(self.settings.get("cloud_api_key") or "").strip()

    def _timeout(self):
        try:
            return max(5, min(120, int(self.settings.get("cloud_timeout", 25))))
        except Exception:
            return 25

    def ready(self):
        """是否已完整配置并启用。"""
        return bool(self.enabled() and self._base_url() and self._model() and self._api_key())

    def endpoint(self):
        url = self._base_url()
        if not url:
            return ""
        if url.endswith("/chat/completions"):
            return url
        if re.search(r"/v\d+$", url):
            return url + "/chat/completions"
        if "api.deepseek.com" in url.lower():
            # DeepSeek 官方文档的图片理解示例用 base_url=https://api.deepseek.com，不带 /v1
            return url + "/chat/completions"
        return url + "/v1/chat/completions"

    # ---------- 请求 ----------
    def _encode(self, image):
        """PIL 图片 -> data URI；小图放大两倍，提升小字可读性。"""
        from PIL import Image

        pil = image if isinstance(image, Image.Image) else Image.fromarray(image)
        pil = pil.convert("RGB")
        if pil.width < 240 and pil.height < 90:
            pil = pil.resize((max(1, pil.width * 2), max(1, pil.height * 2)), Image.LANCZOS)
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    def _post(self, payload):
        url = self.endpoint()
        if not url:
            raise RuntimeError("未填写服务地址")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self._api_key(),
            "User-Agent": "WarframeAtlas/1.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=self._timeout()) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                detail = ""
            raise RuntimeError(f"HTTP {exc.code} {detail}".strip())
        except urllib.error.URLError as exc:
            raise RuntimeError(f"网络不可用：{exc.reason}")

    def _payload(self, data_uri, prompt):
        return {
            "model": self._model(),
            "temperature": 0,
            "max_tokens": 256,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }],
        }

    @staticmethod
    def _content(data):
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content
                              if isinstance(part, dict))
        return str(content or "")

    @staticmethod
    def _clean(text):
        text = str(text or "").strip()
        if not text:
            return ""
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
        # 名称都在单行卡片上，模型偶尔会补一句解释，只取第一行
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return ""
        text = lines[0].strip("\"'“”‘’` ")
        text = re.sub(r"^(图片中?的文字[：:]?|文字[：:]|OCR[：:])\s*", "", text)
        return text.strip()

    def _recognize_single(self, image):
        try:
            data = self._post(self._payload(self._encode(image), "只输出图片里的文字，"
                                                               "原样输出，不要翻译、不要解释、"
                                                               "不要加引号。没有文字就输出空字符串。"))
            return self._clean(self._content(data))
        except Exception as exc:
            self.last_error = str(exc)[:200]
            return ""

    @staticmethod
    def _compose(images):
        """把一批文字块拼成一张竖图，白色间隔作为分隔。"""
        from PIL import Image

        width = max(im.width for im in images) + 16
        height = sum(im.height for im in images) + 8 * (len(images) - 1) + 16
        canvas = Image.new("RGB", (width, height), (255, 255, 255))
        y = 8
        for img in images:
            canvas.paste(img.convert("RGB"), (8, y))
            y += img.height + 8
        return canvas

    def _parse_list(self, content, count):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(content or "").strip()).strip()
        start, end = text.find("["), text.rfind("]")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(text[start:end + 1])
        except Exception:
            return None
        if not isinstance(data, list) or len(data) != count:
            return None
        out = []
        for item in data:
            if isinstance(item, dict):
                item = item.get("text") or item.get("t") or ""
            out.append(str(item or "").strip().strip("\"'“”‘’` "))
        return out

    def _recognize_batch(self, images):
        """一批一次请求；数量对不上就退回逐张请求（仍然只用在线模型）。"""
        try:
            data = self._post(self._payload(self._encode(self._compose(images)),
                                            PROMPT.format(n=len(images))))
            texts = self._parse_list(self._content(data), len(images))
        except Exception as exc:
            self.last_error = str(exc)[:200]
            texts = None
        if texts is None:
            return [self._recognize_single(im) for im in images]
        return texts

    def recognize_screen(self, image, count):
        """后台整屏识别：整张截图发一次，返回长度正好为 count 的列表；行数对不上返回 None。

        对应“把每屏截取的直接给在线模型发过去”：整屏只发一次请求。
        """
        if not self.ready() or count <= 0:
            return None
        try:
            data = self._post(self._payload(self._encode(image),
                                            SCREEN_PROMPT.format(n=count)))
            return self._parse_list(self._content(data), count)
        except Exception as exc:
            self.last_error = str(exc)[:200]
            return None

    def recognize_many(self, images):
        """返回与 images 等长的文字列表；失败项为空字符串，不退回本地模型。"""
        if not images:
            return []
        if not self.ready():
            return ["" for _ in images]
        start = time.perf_counter()
        out = []
        for index in range(0, len(images), BATCH_SIZE):
            out.extend(self._recognize_batch(images[index:index + BATCH_SIZE]))
        self.last_ms = (time.perf_counter() - start) * 1000
        return out

    def probe(self):
        """测试连接：现场画一张带文字的图发过去，返回 (ok, 说明文字)。"""
        from PIL import Image, ImageDraw, ImageFont

        if not self.ready():
            return False, "请先填写服务地址、模型名和 API Key"
        img = Image.new("RGB", (360, 96), (18, 20, 26))
        draw = ImageDraw.Draw(img)
        font = None
        for name in ("arial.ttf", "segoeui.ttf", "msyh.ttc"):
            try:
                font = ImageFont.truetype(name, 40)
                break
            except Exception:
                continue
        if font is None:
            font = ImageFont.load_default()
        draw.text((18, 24), "Warframe 测试", fill=(235, 238, 245), font=font)
        start = time.perf_counter()
        text = self._recognize_single(img)
        ms = (time.perf_counter() - start) * 1000
        if not text:
            err = (self.last_error or "").strip()
            low = err.lower()
            if any(k in low for k in ("image", "vision", "multimodal", "image_url",
                                      "不支持图片", "图片输入", "modality")):
                return False, (f"该模型/接口不支持图片输入（模型：{self._model()}）：{err}。"
                               f"DeepSeek 请用官方地址 https://api.deepseek.com + 模型名 deepseek-flash，"
                               f"deepseek-chat / deepseek-reasoner 不支持图片。")
            return False, f"连接失败（模型 {self._model()}）：{err or '没有读到文字，确认这个模型支持图片输入'}"
        return True, f"可用：读到「{text[:20]}」，耗时 {ms:.0f} ms"
