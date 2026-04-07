import os
import requests
from dotenv import load_dotenv

# .env에서 TELEGRAM_BOT_TOKEN 읽기
load_dotenv()
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')

def main():
    if not TELEGRAM_BOT_TOKEN:
        print('❌ TELEGRAM_BOT_TOKEN이 .env에 없습니다.')
        return
    url = f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates'
    try:
        resp = requests.get(url, timeout=10)
        data = resp.json()
        if not data.get('ok'):
            print(f'❌ API 호출 실패: {data}')
            return
        results = data.get('result', [])
        if not results:
            print('먼저 텔레그램 봇에게 아무 메시지 보내세요')
            return
        # 가장 최근 메시지에서 chat_id 추출
        last_message = results[-1]
        message = last_message.get('message') or last_message.get('edited_message')
        if not message or 'chat' not in message:
            print('메시지에서 chat_id를 찾을 수 없습니다.')
            return
        chat_id = message['chat']['id']
        print(f'당신의 chat_id: {chat_id}')
    except Exception as e:
        print(f'❌ 예외 발생: {e}')

if __name__ == '__main__':
    main()
