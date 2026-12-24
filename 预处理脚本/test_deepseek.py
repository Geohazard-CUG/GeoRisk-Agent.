
import os
from openai import OpenAI

api_key = os.getenv("DEEPSEEK_API_KEY")

if not api_key:
    raise RuntimeError("没有找到 DEEPSEEK_API_KEY")

client = OpenAI(
    api_key=api_key,
    base_url="https://api.deepseek.com"
)

response = client.chat.completions.create(
    model="deepseek-flash",
    messages=[
        {
            "role": "user",
            "content": "请用中文回答：DeepSeek API 已经连接成功。"
        }
    ],
    extra_body={
        "thinking": {
            "type": "disabled"
        }
    }
)

print(response.choices[0].message.content)
