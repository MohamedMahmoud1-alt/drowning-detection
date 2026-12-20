"""The JavaScript and Python ACK signatures must stay identical.

Telegram's callback_data is signed inside the workflow (JavaScript, n8n's Code
node) and verified in ``src/ack_tokens.py`` (Python) by the tests and by the ACK
service. Two implementations of one algorithm drift silently, so this test runs
both on the same inputs and compares.

Node is not required: without it the test skips rather than fails, because the
point is to catch drift on a machine that has it, not to make the suite depend
on a JavaScript runtime.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest

from support import SECRET

from ack_tokens import build_callback_data, callback_signature

JS = r"""
const crypto = require('crypto');
const [secret, incidentId] = process.argv.slice(-2);
const sig = crypto.createHmac('sha256', secret).update(incidentId).digest('hex').slice(0, 16);
process.stdout.write(JSON.stringify({ sig, callback: 'ack:' + incidentId + ':' + sig }));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTokenParity(unittest.TestCase):
    def test_javascript_and_python_agree(self) -> None:
        cases = [
            "dd-20261220T120000Z-abcdef-003-01",
            "dd-r1-007-02",
            "dd-20261220T120000Z-abcdef-012-01",
        ]
        for incident in cases:
            out = subprocess.run(
                ["node", "-e", JS, SECRET, incident],
                capture_output=True, text=True, timeout=30, check=True,
            ).stdout
            from_js = json.loads(out)
            self.assertEqual(from_js["sig"], callback_signature(SECRET, incident), incident)
            self.assertEqual(from_js["callback"], build_callback_data(SECRET, incident), incident)


if __name__ == "__main__":
    unittest.main(verbosity=2)
