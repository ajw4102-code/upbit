import os
import requests
from dotenv import load_dotenv

# 1. .env 로드
load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

# 2. 토큰/채팅ID 확인
def check_env_vars():
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print('❌ TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID가 .env에 없습니다. 값을 확인하세요.')
        return False
    return True

def send_telegram_message(token, chat_id, message):
    url = f'https://api.telegram.org/bot{token}/sendMessage'
    data = {
        'chat_id': chat_id,
        'text': message
    }
    try:
        response = requests.post(url, data=data, timeout=10)
        if response.status_code == 200:
            print('✅ 메시지 전송 성공')
        else:
            print(f'❌ 실패 ({response.status_code}) {response.text}')
    except Exception as e:
        print(f'❌ 예외 발생: {e}')

def main():
    if not check_env_vars():
        return
    test_message = '자동매매 봇 텔레그램 연결 테스트 성공'
    send_telegram_message(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, test_message)

if __name__ == '__main__':
    main()
