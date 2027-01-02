pkgdatadir = get_option('prefix') / get_option('datadir') / meson.project_name()
moduledir = pkgdatadir / 'streamline'
gnome = import('gnome')

# Main application resources
gnome.compile_resources(
    'streamline',
    'streamline.gresource.xml',
    gresource_bundle: true,
    install: true,
    install_dir: pkgdatadir,
)

python = import('python')

conf = configuration_data()
conf.set('PYTHON', python.find_installation('python3').full_path())
conf.set('VERSION', meson.project_version())
conf.set('localedir', get_option('prefix') / get_option('localedir'))
conf.set('pkgdatadir', pkgdatadir)

configure_file(
    input: 'streamline.in',
    output: 'streamline',
    configuration: conf,
    install: true,
    install_dir: get_option('bindir'),
    install_mode: 'r-xr-xr-x',
)

streamline_sources = [
    '__init__.py',
    'api.py',
    'app.py',
    'auto_refresh.py',
    'backup.py',
    'cache.py',
    'card_grid.py',
    'cli.py',
    'clip_page.py',
    'config.py',
    'credentials_loader.py',
    'dialogs.py',
    'formatting.py',
    'image_cache.py',
    'main.py',
    'notifications.py',
    'paths.py',
    'player.py',
    'preferences.py',
    'streamer_list.py',
    'streamer_menu.py',
    'streamers.py',
    'tasks.py',
    'theme.py',
    'thumbnails.py',
    'twitch_cache.py',
    'vod_page.py',
    'widgets.py',
    'window.py',
]

# Include local credential overrides when present (gitignored).
fs = import('fs')
if fs.is_file('credentials.py')
    streamline_sources += ['credentials.py']
endif

install_data(streamline_sources, install_dir: moduledir)

install_subdir(
    'chat',
    install_dir: moduledir,
    exclude_directories: ['__pycache__'],
)

install_subdir(
    'discover',
    install_dir: moduledir,
    exclude_directories: ['__pycache__'],
)
