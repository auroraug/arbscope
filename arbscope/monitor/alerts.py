import requests
import logging

logger = logging.getLogger(__name__)

def send_alert(message: str, title: str = 'Alert', priority: str = 'default', tags: str = 'warning,rotating_light'):
    try:
        requests.post('https://ntfy.sh/opinion', 
            data=message.encode('utf-8'),
            headers={
                'Title': title,
                'Priority': priority,
                'Tags': tags
            })
    except requests.RequestException as e:
        logger.error(f"Failed to send alert: {e}")

def main():
    send_alert('Test alert', title='Test', priority='5', tags='warning,rotating_light,sos')

if __name__ == '__main__':
    main()