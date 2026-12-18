# App resources

For every app create a folder named **exactly like the second column** of `apps.txt`:

```
apps/
└── KeePassDX/
    ├── icon.png            <- icon (png, jpg, webp, svg, ico, gif)
    ├── description.txt     <- optional: custom description (otherwise the repo description is used)
    └── screenshots/        <- optional: screenshots, sorted by file name
        ├── 1.png
        └── 2.png
```

Everything except the folder is optional. Without an icon the site shows the first letter of the name;
without screenshots the gallery is simply hidden.
