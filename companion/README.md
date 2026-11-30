# Real Dice Cam

Мод для Baldur's Gate 3: проверки навыков с экраном d20 можно бросать настоящим кубиком. Камера телефона снимает стол, программа ловит бросок, распознаёт число и подставляет его в поле. Ты подтверждаешь его клавишей Enter, и результат уходит в игру. Можно вместо этого нажать «Электронный бросок» или обычную кнопку броска в самой игре.

Основа — [Smart Dice Rolls](https://github.com/tpetsas/bg3-smart-dice-rolls) от SkyExplosionist (MIT). Его DLL подменяет результат проверки; здесь источник числа заменён с кубов Pixels на камеру.

Работает только для проверок с экраном d20 (диалоги, взаимодействия). Атаки и спасброски в бою бросает игра.

## Как устроено

```
BG3 ── xinput1_4.dll (загрузчик) ── mods\real-dice-cam.dll
                                        │  \\.\pipe\RealDiceRoll    запрос броска → число / electronic / cancelled
                                        │  \\.\pipe\RealDiceEvents  «игра бросила сама»
                                   mods\RealDiceCam\RealDiceCam.exe  (камера + окно)
```

## Установка

1. Собрать DLL (Visual Studio 2022):
   ```powershell
   cmake -S . -B build -G "Visual Studio 17 2022" -A x64
   cmake --build build --config Release
   ```
2. Собрать программу: `companion\build_exe.ps1`.
3. Установить в игру: `install.ps1 -GameBin "...\Baldurs Gate 3\bin"`. Удаление: тот же скрипт с `-Uninstall`.
4. В Steam выключить Steam Input для BG3 (Свойства → Контроллер), иначе загрузчик не подхватится.
5. BG3 запускать в оконном режиме без рамки: окну мода нужен фокус для ввода с клавиатуры.

Оригинальный Smart Dice Rolls нужно удалить: оба мода перехватывают одну и ту же функцию.

## Первая настройка

Запусти программу (`python -m realdice` из папки `companion` или `RealDiceCam.exe`):

1. **Настройки → Камера**: «Найти камеры», выбрать камеру телефона, «Подключить». Телефон закрепи над столом и направь камеру вниз.
2. **Выделить зону броска**: обвести мышкой на видео место, куда падает кубик.
3. **Запомнить пустой стол**: кубика в кадре быть не должно.
4. **Датасет → Режим сбора данных**: бросай d20 и вводи выпавшее число. Нужно хотя бы по 5 снимков каждой грани, это ~100–150 бросков. Подписанные снимки копятся и во время обычной игры.
5. **Переобучить модель**: после этого число подставляется само, остаётся проверить его и нажать Enter.

### Обучение на видеокарте

С видеокартой NVIDIA обучение идёт на ней само, если в venv стоит torch с CUDA:

```powershell
.venv\Scripts\pip install --ignore-installed --no-deps torch --index-url https://download.pytorch.org/whl/cu130
```

Принудительно на процессоре: `python train.py --device cpu`. Устройство и время обучения пишутся на вкладке «Журнал».

## В игре

Когда появляется экран проверки, окно Real Dice Cam выходит вперёд. Дальше:

- бросай d20 → «Кубик катится…» → число подставлено → **Enter**;
- при преимуществе или помехе — два броска подряд;
- **Электронный бросок** — бросает игра;
- обычная кнопка броска в игре тоже работает, окно само закроет ожидание.

Если без контроллера клик не попадает по кнопке броска, поправь `click_norm_x/y` в `mods\real-dice-cam-mod.ini`.

## Проверки без игры

```powershell
.venv\Scripts\python tools\protocol_selftest.py                  # протокол с DLL
.venv\Scripts\python tools\synthetic_motion_test.py фото.jpg     # детектор: тряска, толчок, броски
.venv\Scripts\python tools\ui_selftest.py фото.jpg               # окно целиком с «фейковой» игрой
.venv\Scripts\python tools\smoke_train.py                        # обучение → ONNX → распознавание
.venv\Scripts\python tools\fake_dll.py roll advantage 1          # запрос к запущенной программе
.venv\Scripts\python -m realdice.motion --record clip.mp4        # записать броски для настройки
.venv\Scripts\python -m realdice.motion --replay clip.mp4 --background clip.background.png --show
```
