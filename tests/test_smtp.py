import smtplib
import unittest
from unittest.mock import patch

from src.email_sender import smtp_session


@patch('src.email_sender.smtplib.SMTP_SSL')
class SmtpTests(unittest.TestCase):
    def test_check_only(self, smtp):
        with smtp_session('test@163.com', 'mock') as server:
            server.login.assert_called_once_with('test@163.com', 'mock')
        server.sendmail.assert_not_called()

    def test_invalid_secret(self, smtp):
        with self.assertRaisesRegex(ValueError, 'EMAIL_PASSWORD'):
            with smtp_session('test@163.com', 'mock\n'):
                self.fail()
        smtp.assert_not_called()

    def test_rejected(self, smtp):
        server = smtp.return_value.__enter__.return_value
        server.login.side_effect = smtplib.SMTPAuthenticationError(535, b'failed')
        with self.assertRaisesRegex(RuntimeError, '535'):
            with smtp_session('test@163.com', 'mock'):
                self.fail()
        server.sendmail.assert_not_called()
