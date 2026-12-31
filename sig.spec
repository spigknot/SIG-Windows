# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs


python_runtime = Path(sys.base_prefix)
runtime_binaries = [
    (str(path), ".")
    for name in ("vcruntime140.dll", "vcruntime140_1.dll")
    for path in [python_runtime / name]
    if path.exists()
]

sounddevice_datas = collect_data_files('_sounddevice_data')
pdfium_datas = collect_data_files('pypdfium2') + collect_data_files('pypdfium2_raw')
pdfium_binaries = collect_dynamic_libs('pypdfium2_raw')

a = Analysis(
    ['src/sig_app.py'],
    pathex=[],
    binaries=runtime_binaries + pdfium_binaries,
    datas=[
        ('assets/appwin.jpg', 'assets'),
        ('assets/appwin.png', 'assets'),
        ('assets/icon.png', 'assets'),
        ('assets/default_nomes.txt', 'assets'),
        # Ícones dos botões da tela de Ocorrência (microfones e pausar).
        ('assets/mic_vermelho.png', 'assets'),
        ('assets/mic_branco.png', 'assets'),
        ('assets/mic_pause.png', 'assets'),
        # Ícone da varinha mágica da oitiva (desenho do usuário,
        # D:\Projetos\Icones\varinha_03.png). Sem esta linha o app cairia no
        # desenho vetorial de reserva, porque o PNG não viajaria no pacote.
        ('assets/varinha_magica.png', 'assets'),
        ('prompts/*.txt', 'prompts'),
    ] + sounddevice_datas + pdfium_datas,
    hiddenimports=[
        'sysconfig',  # usado pelas dependências externas do VAD
        '_cffi_backend',
        '_sounddevice_data',
        'sounddevice',
        'websocket',
        'win32com.client',
        'pythoncom',
        'pywintypes',
        'pypdfium2',
        'pypdfium2_raw',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'silero_vad',
        'silero_vad.utils_vad',
        'silero_vad.model',
        'numpy',
        'onnxruntime',
        'torch',
        'torchaudio',
        'webrtcvad',
        'soundfile',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='sig',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # Evita falhas de carregamento do python311.dll em máquinas que rejeitam
    # DLLs comprimidas ou que ainda não têm o runtime VC instalado.
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/icon.ico'],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='sig',
)
