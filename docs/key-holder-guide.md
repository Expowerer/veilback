# Key holder guide

For people with the `surveys_key_holder` scope. A cycle's answer key is split into three parts at launch,
one per holder. Any two parts open the results (in dev mode a cycle may have two holders, and then both are
needed). No single person, including you, can open results alone.

> No independent security review has been done ([SECURITY.md](../SECURITY.md)). In test and dev mode the holder
> pages carry the chip «тестовий режим» [test mode], and the page «Як захищена анонімність» [How anonymity is protected] says
> «тест · аудит безпеки ще не пройдено» [test, security audit not yet passed].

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

## The cycle code

Right after a launch, each seated holder of a real 360 cycle helps to publish its verification code. The app never
shows the code to respondents, because a server that swapped the keys could hand out a matching code too.

1. Open «Код циклу» [Cycle code], `/app/holder/code` (the link is on «Ключ тримача»). Your browser computes the
   code from the cycle's public keys and shows a short form (4 × 4 characters) and the full one.
2. Compare the short code with the other holders **directly**: a call or a private chat, not through the portal.
   **If the codes differ, post nothing and tell HR.**
3. One holder presses «Скопіювати посилання» [Copy link] and posts that one link where all staff see it. Everyone
   gets the same link. Do not send different links to different people.
4. The other holders open their own page and reply under the post that the code is the same. Compare the full code
   after `k=` in the posted link.
5. Then one of you presses «Код оголошено» [Code announced]. It cannot be taken back. Press it only after the
   link is posted: the launch mail and the reminders of a real cycle wait for it.

A cycle admin is never a holder and never does this. The code is not a secret.

## The service fingerprint (once)

Українською: [key-holder-guide.uk.md](key-holder-guide.uk.md).

Only when your deployment lets the unlock service open real results (off by default). The pages «Ключ тримача» and
«Відкриття результатів» then show a card «Відбиток ключа службової програми» [Service key fingerprint].

1. Get the fingerprint **outside the application** from the person who runs the server: in person, in a call or on paper.
   The application never shows it. Do not take it from a mail or page the server could have changed.
2. Type or paste at least 32 characters (8 groups of 4) and press «Запам’ятати в цьому браузері» [Save in this browser].
3. In another browser, or after clearing site data, enter it again. A key file created after this step carries it too.

If a page says the service key **has changed**, send nothing until that person has given you the new fingerprint outside
the application and the reason for the change.

## At unlock

An admin opens a 48-hour window; you and the admin get a mail. If you did not expect the window, send nothing.

**A window signed by the service** needs no code: choose your key file, type the passphrase, then steps 4 to 6 below.
Your browser checks the signature against your saved fingerprint, and that it is the open window the page shows, and
sends nothing without both. While your deployment has a service key registered, a window without a valid signature is
not trusted: there is no code to type. Send nothing and tell the person who runs the server.

**A window started by hand** (not signed, only where no service key is registered): the operator starts the unlock worker and sends you a short window
fingerprint outside the app. If nobody did, send nothing and tell the admin.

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
- **Two holders of one cycle lose their files**: that cycle's results can never be opened. The cycle stays closed.
- **The file or passphrase leaked**: tick the confirmation and press «Повідомити про витік» [Report a leak].
  - Every live key of yours is revoked; register a new one.
  - Every open cycle launched with that key is flagged. HR, admins and that cycle's other holders see a
    warning with the count of leak reports.
  - If two holders of one cycle report a leak, the cycle is abandoned the next time the unlock worker starts.
    Its answers are destroyed unread.

## If a holder leaves

A holder who is no longer in the directory copy loses access at once. Their part cannot be used. The launch
and unlock pages warn about it.

- One holder gone: the other two can open the results.
- Two holders gone: the cycle cannot be opened. A test cycle is abandoned the next time the unlock worker
  starts, and its answers are destroyed unread. A real cycle stays closed until the operator confirms the abandon
  with a separate command.
- In a dev 2-of-2 cycle, one holder gone is already enough to make the cycle unopenable. The automatic
  abandon rule only counts two holders gone, so such a cycle is not abandoned automatically.

Holder keys are matched by e-mail address. If your address changes, register a key again for new cycles. In a cycle
already launched your seat stays yours: keep the old key file for it
([SECURITY.md](../SECURITY.md), item 1).
