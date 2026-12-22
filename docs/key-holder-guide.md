# Key holder guide

For people with the `surveys_key_holder` scope. A cycle's answer key is split into three parts at launch,
one per holder. Any two parts open the results (in dev mode a cycle may have two holders, and then both are
needed). No single person, including you, can open results alone.

> In this release the unlock steps work only for test cycles (see [README.md](README.md#read-this-first-what-this-release-can-do)).
> The holder pages carry the chip «тест · аудит безпеки ще не пройдено» [test, security audit not yet passed].

## Why a holder cannot be an admin

Holders exist so that the people who run cycles cannot open the results. So a `surveys_admin`:

- cannot open «Ключ тримача» [Key holder key];
- is not offered as a candidate at launch;
- is refused if named anyway, by the app and by a database trigger;
- cannot confirm a share in an unlock window.

If you hold both scopes, the holder pages refuse you until one scope is removed. If the admin grant is given
to a named holder of a cycle that is not yet aggregated, the grants sync does not copy it. That grant takes
effect only after the cycle is aggregated.

## Create your key file (once)

Screen: «Ключ тримача», `/app/holder/key`.

1. Under «1 · Створити ключ» [Create a key], type a passphrase of at least 12 characters twice.
2. Press «Створити ключ і завантажити файл» [Create key and download file].
   - Your browser makes the key pair.
   - Only the public half goes to the server.
   - The private half is encrypted with your passphrase and downloaded as a `.json` file. The page keeps no
     copy, in the browser or on the server.
3. Under «2 · Перевірити файл ключа» [Check the key file], select the downloaded file again, type the
   passphrase and press «Перевірити файл» [Check file]. The server sends a challenge that only your private
   key can open. When your browser answers it, the key becomes «активний» [active].

Until the key is active, no cycle that names you can be launched.

## Keeping the file

- Keep the file offline or in a personal password manager. Do not keep it in e-mail or chat.
- The file holds your e-mail address and public key in plain form, and the private key sealed under your
  passphrase.
- The passphrase is what protects the private key. Someone who gets the file still needs the passphrase. Do
  not store the two together.
- The file name contains the first 8 characters of the key fingerprint.
- Once a year the page reminds you to create a new key. Your old file is still needed for every open cycle
  that was launched with it. The table «Відкриті цикли та потрібні файли ключа» [Open cycles and the key
  files they need] lists them; «старий файл, збережіть» [old file, keep it] marks the ones that need an
  older file. Keep the old file until those cycles are finished.

## At unlock

An admin opens a 48-hour window. The operator then starts the unlock worker and sends you a short window
fingerprint outside the app.

1. Open «Відкриття результатів» [Opening results], `/app/unlock`. The cycle's card names you as «Тримач N»
   [Holder N].
2. Compare the worker version shown on the card with the one the operator gives you.
3. Type the window fingerprint (4 × 4 characters), select your key file and type your passphrase.
4. Press «Перевірити частину ключа» [Check key share]. Your browser:
   - opens your file;
   - decrypts your part of the cycle key;
   - checks it against the cycle's published fingerprint;
   - encrypts it to the worker's one-time key.
5. Press «Підтвердити й надіслати» [Confirm and send]. The server only ever sees the encrypted part.
6. You cannot replace a part once sent. If it was wrong, the admin cancels the window and opens a new one.

When two parts have arrived, the worker builds the reports and destroys the raw answers. If the operator
restarts the worker, it makes a new key and you confirm again.

## If a key is lost or leaks

- **One holder loses the file**: the other two can still open that cycle. Create a new key for future cycles.
- **Two holders of one cycle lose their files**: that cycle's results can never be opened.
- **The file or passphrase leaked**: press «Повідомити про витік» [Report a leak].
  - Every live key of yours is revoked; register a new one.
  - Every open cycle launched with that key is flagged. HR, admins and that cycle's other holders see a
    warning with the count of leak reports.
  - If two holders of one cycle report a leak, the cycle is abandoned the next time the unlock worker starts.
    Its answers are destroyed unread.

## If a holder leaves

A holder who is no longer in the directory copy loses access at once. Their part cannot be used. The launch
and unlock pages warn about it.

- One holder gone: the other two can open the results.
- Two holders gone: the cycle can never be opened. It is abandoned the next time the unlock worker starts,
  and its answers are destroyed unread.
- In a dev 2-of-2 cycle, one holder gone is already enough to make the cycle unopenable. The automatic
  abandon rule only counts two holders gone, so such a cycle is not abandoned automatically.

Holder keys are matched by e-mail address. If your address changes, your key must be registered again
([SECURITY.md](../SECURITY.md), item 1).
