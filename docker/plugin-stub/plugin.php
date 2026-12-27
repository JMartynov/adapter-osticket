<?php
// SPDX-License-Identifier: MIT
// Stand-in for osticket-ai-bridge where that repository is not checked out, for example in CI.
// It only proves that osTicket sees a plugin in the mounted folder; it does nothing.
return array(
    'id' => 'ai-bridge:stub',
    'version' => '0.0.0',
    'name' => 'AI Bridge (stub)',
    'author' => 'Support Agent Framework',
    'description' => 'Empty stand-in for the smoke test.',
    'plugin' => 'stub.php:AiBridgeStub',
);
