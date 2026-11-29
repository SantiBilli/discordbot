import asyncio
import struct
import unittest
from types import SimpleNamespace

import davey
from discord.gateway import DiscordVoiceWebSocket


# Public MLS test vectors from davey's test_session.py (MIT).
# https://github.com/Snazzah/davey/blob/73bcec27b7190ce47088c831e0aa72600cc657e7/davey-python/test/test_session.py
EXTERNAL_SENDER = bytes.fromhex(
    "404104ca1a2b102501d0672bd45ed74ffb83e078b2ba5b12c3f69fad56f083b6a35fc989c6736b58"
    "52b5aecdfcdf206e156d3d1dba8e3e5b2f89fc0c16f11614e84e4a00010100"
)
ADD_MEMBER = bytes.fromhex(
    "41f000010001080cde77eadc823033000000000000000002000000000002000100010002404104a6"
    "1acd34ff0548e6f767cc4df9619b51ba5814d52ee558284fc554405768e9e741ba32276414941b7c"
    "0190dcb5dfc3349a168f1247ecbdf6fc69f3eecab3765d404104f44da24e5aa9f73796fa38be1155"
    "56e6b7d4f6ba55d2ecc3f1b9d198af6237e3fc8fc635996b6c76e77b4acace33f5cfd745ad0d540d"
    "d6f03f0da85c82e14714404104e7793985ed074af49568b53cf2e3974688279f02ee8d7c7df099ce"
    "3c7a1a28e747f59a7c7c23e9ef4f7815fb3469f39ea124f8b76712c41b763a55b867e6b48b000108"
    "02333999400200000200010200020000020001010000000000000000ffffffffffffffff00404830"
    "46022100d874dc777d4ede7e6d3374f737bc1394ac0ffd0635abdc9d02b3e359e059466a022100e6"
    "2e97aefd5c6b32ff0ac5c5159dbe94f6f5a01bd0dd14a9dcc4d1e6248972ac004047304502205168"
    "abdf8d83a48daf8d5960afb305022de707c7496087feb43004c9fd2be5e80221008312a6f6df1ff5"
    "93671a39f9966f6d1caef43e0c6d53c74300ba089ceeecfbf440473045022100cdbe804ba06a9be1"
    "7615fe3c7f9055f31a6d0ea9402dd9fda6d109e9a3cb632b022067409e59f6b7f0a3eddd330a092a"
    "6c13d99d12abaebe0d6d40a0dae435c2a7a2"
)
# One 20 ms Opus frame containing a 440 Hz tone. DAVE passes silence frames through.
TONE = bytes.fromhex(
    "78815a0611410aef00025c3e16f99389a4d03ccff1da1b48e1ff731315db1f1eea5c4a281a583fd7"
    "901583f5b38e01be605974c91b233704a7add629cfcdd3739f"
)


class VoiceEncryptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_group_join_installs_an_audio_encryption_key(self):
        session = davey.DaveSession(1, 158049329150427136, 927310423890473011)
        session.set_external_sender(EXTERNAL_SENDER)
        session.get_serialized_key_package()
        proposal = session.process_proposals(davey.ProposalsOperationType.append, ADD_MEMBER)
        self.assertIsNotNone(proposal)

        gateway = DiscordVoiceWebSocket(None, asyncio.get_running_loop())
        gateway._connection = SimpleNamespace(dave_session=session, dave_protocol_version=1)
        # In a fresh group Discord announces the commit with transition ID zero.
        header = struct.pack(">HBH", 1, gateway.MLS_ANNOUNCE_COMMIT_TRANSITION, 0)
        await gateway.received_binary_message(header + proposal.commit)

        self.assertNotEqual(session.encrypt_opus(TONE), TONE)
        self.assertEqual(session.get_encryption_stats().successes, 1)
