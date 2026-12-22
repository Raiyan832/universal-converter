# Generate our own fixed-layout pages and independent rendering references.
param([Parameter(Mandatory = $true)][string]$Directory)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName WindowsBase, PresentationCore, PresentationFramework, ReachFramework, System.Printing
$Destination = (Resolve-Path -LiteralPath $Directory).Path
$Document = [System.Windows.Documents.FixedDocument]::new()
$File = Join-Path $Destination "wpf.xps"
if (Test-Path -LiteralPath $File) { throw "Choose an empty fixture folder" }

function Add-PageElement($Page, $Item, [double]$X, [double]$Y) {
    [System.Windows.Documents.FixedPage]::SetLeft($Item, $X)
    [System.Windows.Documents.FixedPage]::SetTop($Item, $Y)
    [void]$Page.Children.Add($Item)
}
function Add-PageLabel($Page, [string]$Text, [double]$Size, [double]$X, [double]$Y) {
    $Label = [System.Windows.Controls.TextBlock]::new()
    $Label.Text = $Text
    $Label.FontFamily = [System.Windows.Media.FontFamily]::new("Segoe UI")
    $Label.FontSize = $Size
    $Label.Foreground = [System.Windows.Media.Brushes]::MidnightBlue
    Add-PageElement $Page $Label $X $Y
}

foreach ($Index in 1,2) {
    $Page = [System.Windows.Documents.FixedPage]::new()
    $Page.Width = if ($Index -eq 1) { 576 } else { 384 }
    $Page.Height = if ($Index -eq 1) { 384 } else { 576 }
    $Page.Background = [System.Windows.Media.Brushes]::White
    $Rectangle = [System.Windows.Shapes.Rectangle]::new()
    $Rectangle.Width = $Page.Width - 64
    $Rectangle.Height = 55
    $Rectangle.Fill = [System.Windows.Media.Brushes]::OrangeRed
    Add-PageElement $Page $Rectangle 32 120
    $Circle = [System.Windows.Shapes.Ellipse]::new()
    $Circle.Width = 64
    $Circle.Height = 64
    $Circle.Fill = [System.Windows.Media.Brushes]::RoyalBlue
    Add-PageElement $Page $Circle 54 212
    Add-PageLabel $Page "Report page $Index" 30 32 32
    Add-PageLabel $Page "Quarterly units 132" 20 32 78
    Add-PageLabel $Page "23.5%" 44 144 211
    if ($Index -eq 2) {
        $Gradient = [System.Windows.Shapes.Rectangle]::new()
        $Gradient.Width = 270
        $Gradient.Height = 64
        $Gradient.Fill = [System.Windows.Media.LinearGradientBrush]::new(
            [System.Windows.Media.Colors]::ForestGreen, [System.Windows.Media.Colors]::Gold, 0.0)
        Add-PageElement $Page $Gradient 32 330
        Add-PageLabel $Page "Second sheet" 17 32 410
    }
    $Size = [System.Windows.Size]::new($Page.Width, $Page.Height)
    $Page.Measure($Size)
    $Page.Arrange([System.Windows.Rect]::new($Size))
    $Page.UpdateLayout()
    $Target = [System.Windows.Media.Imaging.RenderTargetBitmap]::new($Page.Width, $Page.Height, 96, 96, [System.Windows.Media.PixelFormats]::Pbgra32)
    $Target.Render($Page)
    $Encoder = [System.Windows.Media.Imaging.PngBitmapEncoder]::new()
    $Encoder.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($Target))
    $Stream = [System.IO.File]::Open((Join-Path $Destination "ref-$Index.png"),[System.IO.FileMode]::CreateNew)
    try { $Encoder.Save($Stream) } finally { $Stream.Dispose() }
    $Content = [System.Windows.Documents.PageContent]::new()
    ([System.Windows.Markup.IAddChild]$Content).AddChild($Page)
    [void]$Document.Pages.Add($Content)
}
$Package = [System.Windows.Xps.Packaging.XpsDocument]::new($File,[System.IO.FileAccess]::ReadWrite)
try {
    $Writer = [System.Windows.Xps.Packaging.XpsDocument]::CreateXpsDocumentWriter($Package)
    $Writer.Write($Document)
} finally { $Package.Close() }
