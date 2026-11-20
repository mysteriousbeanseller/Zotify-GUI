using System.Collections.ObjectModel;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Storage.Pickers;

namespace Zotify.WinUI;

public sealed partial class MainWindow
{
    private readonly ObservableCollection<CdTrack> cdTracks = new();
    private readonly ComboBox cdDrive = new() { Header = "CD writer", PlaceholderText = "Refresh to find a CD writer", MinWidth = 300, HorizontalAlignment = HorizontalAlignment.Stretch };
    private readonly ListView cdList = List();
    private readonly TextBlock cdStatus = Label("Add your downloaded music or other local audio files.");
    private readonly TextBlock cdCapacity = Label("0 tracks � 0:00 / 80:00", 13);
    private readonly ProgressBar cdProgress = new() { Maximum = 4800, Height = 4 };
    private readonly List<Button> cdButtons = new();
    private CancellationTokenSource? cdCancellation;
    private bool cdBusy;

    private Button CdButton(string title, Func<Task> action, bool primary = false)
    {
        var button = Button(title, async () => { if (!cdBusy) await action(); }, primary, operation: false);
        cdButtons.Add(button); return button;
    }

    private UIElement CdPage()
    {
        cdList.ItemsSource = cdTracks;
        var panel = new Grid { RowSpacing = 16 };
        foreach (var h in new[] { GridLength.Auto, GridLength.Auto, new GridLength(1, GridUnitType.Star), GridLength.Auto }) panel.RowDefinitions.Add(new RowDefinition { Height = h });
        panel.Children.Add(Stack(Heading("Burn audio CD"), Label("Your collection, on disc. Make a standard audio CD for a CD player.", 13)));
        var refresh = CdButton("Refresh drives", RefreshCdDrivesAsync);
        var add = CdButton("+ Add music", AddCdMusicAsync, true);
        var moveUp = CdButton("Move up", () => { MoveCdTrack(-1); return Task.CompletedTask; });
        var moveDown = CdButton("Move down", () => { MoveCdTrack(1); return Task.CompletedTask; });
        var remove = CdButton("Remove", () => { if (cdList.SelectedItem is CdTrack t) cdTracks.Remove(t); UpdateCdCapacity(); return Task.CompletedTask; });
        var controls = Card(Stack(cdDrive, Line(refresh, add), Line(moveUp, moveDown, remove), cdCapacity, cdProgress));
        Grid.SetRow(controls, 1); panel.Children.Add(controls);
        Grid.SetRow(cdList, 2); panel.Children.Add(cdList);
        var burn = CdButton("Burn audio CD", BurnCdAsync, true);
        var cancel = Button("Stop", () =>
        {
            cdCancellation?.Cancel();
            if (cdBusy) cdStatus.Text = "Stop requested. If writing has begun, the current track and disc finalization must finish.";
            return Task.CompletedTask;
        }, operation: false);
        var footer = Stack(cdStatus, Line(burn, cancel), Label("Blank CD-R / CD-RW required. Track-at-once adds gaps between songs. Short tracks are padded to 4 seconds. Actual disc capacity is checked before writing.", 12));
        Grid.SetRow(footer, 3); panel.Children.Add(footer);
        return panel;
    }

    private void SetCdBusy(bool value)
    {
        cdBusy = value; cdDrive.IsEnabled = !value; cdList.IsEnabled = !value;
        foreach (var button in cdButtons) button.IsEnabled = !value;
        cdProgress.IsIndeterminate = value;
    }
    private void UpdateCdCapacity()
    {
        var seconds = cdTracks.Sum(t => Math.Max(4, t.Seconds) + 2);
        cdCapacity.Text = $"{cdTracks.Count} tracks � {(int)seconds / 60}:{(int)seconds % 60:00} / 80:00 including track gaps (74-minute discs hold less)";
        cdProgress.Value = Math.Min(seconds, 4800);
    }
    private void MoveCdTrack(int offset)
    {
        int index = cdList.SelectedIndex, next = index + offset;
        if (index < 0 || next < 0 || next >= cdTracks.Count) return;
        cdTracks.Move(index, next); cdList.SelectedIndex = next;
    }
    private async Task RefreshCdDrivesAsync()
    {
        SetCdBusy(true);
        try
        {
            var drives = await CdBurner.DrivesAsync(); cdDrive.ItemsSource = drives;
            if (drives.Count > 0) cdDrive.SelectedIndex = 0;
            cdStatus.Text = drives.Count == 0 ? "No compatible CD writer found. Connect a USB CD writer, then refresh." : "Writer found. Insert a blank CD-R or CD-RW when you are ready.";
        }
        finally { SetCdBusy(false); }
    }
    private async Task AddCdMusicAsync()
    {
        SetCdBusy(true);
        using var cancellation = new CancellationTokenSource(); cdCancellation = cancellation;
        try
        {
            var picker = new FileOpenPicker { SuggestedStartLocation = PickerLocationId.MusicLibrary };
            foreach (var ext in new[] { ".mp3", ".flac", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".aiff", ".alac" }) picker.FileTypeFilter.Add(ext);
            WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(this));
            var files = await picker.PickMultipleFilesAsync();
            foreach (var file in files)
            {
                cancellation.Token.ThrowIfCancellationRequested();
                if (cdTracks.Count >= 99) throw new InvalidOperationException("An audio CD supports up to 99 tracks.");
                cdStatus.Text = "Reading " + file.Name;
                cdTracks.Add(await CdBurner.InspectAsync(file.Path, Path.Combine(AppContext.BaseDirectory, "bin"), cancellation.Token));
                UpdateCdCapacity();
            }
            cdStatus.Text = "Tracks play in the order shown. Select a track and use Move up or Move down.";
        }
        catch (OperationCanceledException) { cdStatus.Text = "Adding files stopped."; }
        finally { cdCancellation = null; SetCdBusy(false); }
    }
    private async Task BurnCdAsync()
    {
        if (cdDrive.SelectedItem is not CdDrive drive) { Error("Refresh drives and select a CD writer first."); return; }
        if (cdTracks.Count == 0) { Error("Add at least one audio file first."); return; }
        SetCdBusy(true);
        using var cancellation = new CancellationTokenSource(); cdCancellation = cancellation;
        bool writingStarted = false;
        try
        {
            var progress = new Progress<string>(text => cdStatus.Text = text);
            using var disc = await CdBurner.PrepareAsync(cdTracks.ToArray(), Path.Combine(AppContext.BaseDirectory, "bin"), progress, cancellation.Token);
            cancellation.Token.ThrowIfCancellationRequested();
            cdStatus.Text = "Audio prepared. Waiting for your confirmation.";
            var seconds = disc.Sectors / 75;
            var dialog = new ContentDialog
            {
                XamlRoot = root.XamlRoot, Title = "Write this audio CD?",
                Content = $"Writer: {drive.Name}\n{cdTracks.Count} tracks � {seconds / 60}:{seconds % 60:00} including gaps\n\nInsert a blank CD-R or CD-RW. Writing changes the disc permanently. Stop finishes the current track and may leave an incomplete album on the disc.",
                PrimaryButtonText = "Burn disc", CloseButtonText = "Cancel", DefaultButton = ContentDialogButton.Close
            };
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) { cdStatus.Text = "Canceled. No disc was written."; return; }
            cancellation.Token.ThrowIfCancellationRequested(); writingStarted = true;
            var complete = await CdBurner.BurnAsync(drive, disc, progress, cancellation.Token);
            cdStatus.Text = complete ? "Disc writing and finalization completed. You can remove the disc." : "Stopped and finalized. The disc may contain only part of your track list.";
        }
        catch (OperationCanceledException) { cdStatus.Text = "Canceled before writing."; }
        catch (Exception ex)
        {
            cdStatus.Text = writingStarted ? "Burn did not complete. The disc may be partially written. " + ex.Message : "Preparation failed. No disc was written. " + ex.Message;
            Error(cdStatus.Text);
        }
        finally { cdCancellation = null; SetCdBusy(false); UpdateCdCapacity(); }
    }
}

