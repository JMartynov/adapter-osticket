<?php
// SPDX-License-Identifier: MIT
// Unpacks a zip archive with PHP's own Phar extension, so that the image needs no extra package.
ini_set('memory_limit', '1G');
[, $archive, $target] = $argv;
(new PharData($archive))->extractTo($target);
