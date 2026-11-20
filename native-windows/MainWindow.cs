using System.Diagnostics;
using System.Text.Json.Nodes;
using Microsoft.UI;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Storage.Pickers;
using Windows.UI;
using static Zotify.WinUI.Protocol;

namespace Zotify.WinUI;

public sealed partial class MainWindow : Window
{
    private readonly BackendClient backend = new();
    private readonly Dictionary<string, JsonObject> jobs = new();
    private readonly Dictionary<string, JobRow> rows = new();
    private readonly Grid root = new();
    private readonly NavigationView nav = new() { PaneDisplayMode = NavigationViewPaneDisplayMode.Left, OpenPaneLength = 216, IsBackButtonVisible = NavigationViewBackButtonVisible.Collapsed, IsSettingsVisible = false };
    private readonly ContentControl page = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch };
    private readonly InfoBar notice = new() { IsOpen = false, IsClosable = true };
    private readonly TextBlock connection = Label("Not connected", 12);
    private readonly TextBlock queueCount = Label("Your queue is empty", 13);
    private readonly TextBlock pageTitle = Heading("Downloads");
    private readonly TextBlock pageSubtitle = Label("Add a Spotify link. Build your music collection.", 13);
    private FrameworkElement? composer;
    private Border? selectedDetails;
    private readonly TextBlock engine = Label("Starting download engine.", 12);
    private readonly TextBox url = new() { PlaceholderText = "Paste a song, album, or playlist link", MinWidth = 240, MinHeight = 44, FontSize = 14, CornerRadius = new CornerRadius(7) };
    private readonly ListView queue = List();
    private readonly TextBlock empty = Label("Your next favorite belongs here.\nPaste a Spotify link above to add it to your queue.", 17);
    private readonly TextBlock detail = Label("Select a download to see details.", 13);
    private readonly TextBox output = new() { Header = "Download folder" };
    private readonly ComboBox codec = new() { Header = "Audio format", MinWidth = 200 };
    private readonly ComboBox quality = new() { Header = "Download quality", MinWidth = 200 };
    private readonly TextBox activity = new() { IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, FontFamily = new FontFamily("Consolas"), MinHeight = 250 };
    private readonly TextBox soulUser = new() { Header = "Soulseek username", Width = 230 };
    private readonly PasswordBox soulPassword = new() { Header = "Password", Width = 230 };
    private readonly TextBox search = new() { PlaceholderText = "Search artist, album, or song", MinWidth = 250 };
    private readonly TextBlock soulState = Label("Not connected", 13);
    private readonly ListView searchResults = List();
    private readonly ListView transfers = List();
    private readonly Dictionary<string, UIElement> pages = new();
    private readonly List<Button> operationButtons = new();
    private readonly Button stop;
    private string section = "queue";
    private bool busy, stopping, loginRequested, ready, allowClose, settingsDirty, loadingSettings, closingPrompt, soulActive;

    private static readonly SolidColorBrush Muted = new(Color.FromArgb(255, 158, 166, 162));
    private static readonly SolidColorBrush Surface = new(Color.FromArgb(255, 23, 26, 24));
    private static readonly SolidColorBrush Stroke = new(Color.FromArgb(255, 48, 54, 50));
    private static readonly SolidColorBrush Accent = new(Color.FromArgb(255, 29, 185, 84));

    public MainWindow()
    {
        Title = "Zotify";
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1180, 820));
        var chrome = Color.FromArgb(255, 12, 15, 13);
        AppWindow.TitleBar.BackgroundColor = chrome;
        AppWindow.TitleBar.ForegroundColor = Colors.White;
        AppWindow.TitleBar.ButtonBackgroundColor = chrome;
        AppWindow.TitleBar.ButtonForegroundColor = Color.FromArgb(255, 190, 198, 193);
        var icon = Path.Combine(AppContext.BaseDirectory, "Assets", "Zotify.ico");
        if (File.Exists(icon)) AppWindow.SetIcon(icon);
        root.Background = new SolidColorBrush(Color.FromArgb(255, 15, 18, 16));
        root.UseLayoutRounding = true;
        root.RequestedTheme = ElementTheme.Dark;
        Content = root;
        var brand = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 9, Margin = new Thickness(16, 18, 12, 26) };
        brand.Children.Add(new Image { Source = new BitmapImage(new Uri(Path.Combine(AppContext.BaseDirectory, "Assets", "Zotify.png"))) { DecodePixelWidth = 96 }, Width = 44, Height = 44 });
        var wordmark = Stack(new TextBlock { Text = "Zotify", FontSize = 23, FontWeight = Microsoft.UI.Text.FontWeights.Bold }, Label("YOUR MUSIC. SAVED.", 9));
        wordmark.Spacing = 1; wordmark.VerticalAlignment = VerticalAlignment.Center; brand.Children.Add(wordmark);
        nav.PaneHeader = brand;
        foreach (var (tag, title, glyph) in new[] { ("queue", "Download queue", "\uE896"), ("library", "Your library", "\uE8F1"), ("soul", "Soulseek search", "\uE721"), ("settings", "Settings", "\uE713"), ("activity", "Activity", "\uE9D9") })
            nav.MenuItems.Add(new NavigationViewItem { Content = title, Tag = tag, Icon = new FontIcon { Glyph = glyph, FontSize = 16 }, FontSize = 13, Margin = new Thickness(5, 2, 5, 2), CornerRadius = new CornerRadius(7) });
        var account = new StackPanel { Margin = new Thickness(20), Spacing = 6 };
        account.Children.Add(Label("SPOTIFY", 10)); account.Children.Add(connection);
        nav.PaneFooter = account;
        root.Children.Add(nav);
        var body = new Grid { Padding = new Thickness(28, 20, 28, 18), RowSpacing = 12 };
        body.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        body.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        body.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        body.Children.Add(notice); Grid.SetRow(page, 1); body.Children.Add(page); Grid.SetRow(engine, 2); body.Children.Add(engine);
        nav.Content = body;
        stop = Button("Stop queue", async () => { stopping = true; await backend.RequestAsync("cancel"); }, operation: false);
        stop.IsEnabled = false;
        pages["queue"] = QueuePage(); pages["library"] = pages["queue"];
        pages["settings"] = SettingsPage(); pages["activity"] = ActivityPage(); pages["soul"] = SoulPage();
        pages["cd"] = CdPage();
        nav.MenuItems.Insert(2, new NavigationViewItem { Content = "Burn audio CD", Tag = "cd", Icon = new FontIcon { Glyph = "\uE958" } });
        nav.SelectionChanged += (_, e) =>
        {
            if (e.SelectedItem is not NavigationViewItem item) return;
            section = (string)item.Tag;
            page.Content = pages[section];
            pageTitle.Text = section == "library" ? "Your library" : "Downloads";
            pageSubtitle.Text = section == "library" ? "Your completed, verified downloads." : "Add a Spotify link. Build your music collection.";
            if (composer is not null) composer.Visibility = section == "library" ? Visibility.Collapsed : Visibility.Visible;
            RenderJobs();
        };
        nav.SelectedItem = nav.MenuItems[0];
        queue.SelectionChanged += (_, _) => RefreshDetail();
        backend.Event += message => DispatcherQueue.TryEnqueue(() => Receive(message));
        backend.Disconnected += message => DispatcherQueue.TryEnqueue(() => { ready = false; SetBusy(false); Error(message); engine.Text = "Download engine stopped"; });
        root.Loaded += async (_, _) => await StartAsync();
        AppWindow.Closing += OnClosing;
    }

    private static TextBlock Label(string text, double size = 14) => new() { Text = text, FontSize = size, FontFamily = new FontFamily("Segoe UI Variable Text"), TextWrapping = TextWrapping.Wrap, Foreground = new SolidColorBrush(Color.FromArgb(255, 166, 175, 169)) };
    private static ListView List()
    {
        var list = new ListView { SelectionMode = ListViewSelectionMode.Single, HorizontalAlignment = HorizontalAlignment.Stretch };
        var style = new Style(typeof(ListViewItem));
        style.Setters.Add(new Setter(Control.HorizontalContentAlignmentProperty, HorizontalAlignment.Stretch));
        style.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(0)));
        style.Setters.Add(new Setter(Control.CornerRadiusProperty, new CornerRadius(7)));
        style.Setters.Add(new Setter(FrameworkElement.MarginProperty, new Thickness(0, 2, 0, 2)));
        list.ItemContainerStyle = style;
        return list;
    }
    private static StackPanel Stack(params UIElement[] elements)
    {
        var panel = new StackPanel { Spacing = 12 };
        foreach (var element in elements) panel.Children.Add(element);
        return panel;
    }
    private static StackPanel Line(params UIElement[] elements)
    {
        var panel = new StackPanel { Spacing = 10, Orientation = Orientation.Horizontal };
        foreach (var element in elements) panel.Children.Add(element);
        return panel;
    }
    private static Border Card(UIElement child) => new() { Background = Surface, BorderBrush = Stroke, BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(9), Padding = new Thickness(18), Child = child };
    private static TextBlock Heading(string text) => new() { Text = text, FontFamily = new FontFamily("Segoe UI Variable Display"), FontSize = 30, FontWeight = Microsoft.UI.Text.FontWeights.Bold };
    private Button Button(string text, Func<Task> action, bool primary = false, bool operation = true)
    {
        var button = new Button { Content = text, Padding = new Thickness(16, 9, 16, 9), MinHeight = 38, FontSize = 13, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, BorderBrush = Stroke, BorderThickness = new Thickness(1) };
        button.CornerRadius = new CornerRadius(7);
        if (primary) { button.Background = Accent; button.Foreground = new SolidColorBrush(Colors.Black); button.BorderThickness = new Thickness(0); }
        if (operation) operationButtons.Add(button);
        button.Click += async (_, _) => { try { await action(); } catch (Exception ex) { Error(ex.Message); } };
        return button;
    }

    private UIElement QueuePage()
    {
        var panel = new Grid { RowSpacing = 16 };
        foreach (var height in new[] { GridLength.Auto, GridLength.Auto, new GridLength(1, GridUnitType.Star), GridLength.Auto }) panel.RowDefinitions.Add(new RowDefinition { Height = height });
        var eyebrow = Label("YOUR COLLECTION", 10); eyebrow.Foreground = Accent; eyebrow.CharacterSpacing = 110;
        var title = Stack(eyebrow, pageTitle, pageSubtitle); title.Spacing = 5; title.Margin = new Thickness(0, 0, 0, 8);
        panel.Children.Add(title);
        var input = new Grid { ColumnSpacing = 10 };
        input.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        input.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        input.Children.Add(url);
        var add = Button("+  Add to queue", async () => { var value = url.Text.Trim(); if (value.Length == 0) return; await backend.RequestAsync("enqueue", new() { ["url"] = value }); url.Text = ""; }, true);
        Grid.SetColumn(add, 1); input.Children.Add(add);
        var tools = Line(Button("Start queue", RunQueueAsync, true), stop, Button("Connect Spotify", LoginAsync), Button("Open folder", OpenOutputAsync, operation: false));
        composer = Card(Stack(input, tools));
        var labels = new Grid { Padding = new Thickness(12, 6, 12, 6) };
        labels.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        labels.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(125) });
        labels.Children.Add(queueCount);
        var statusLabel = Label("STATUS", 10); statusLabel.CharacterSpacing = 100; statusLabel.HorizontalAlignment = HorizontalAlignment.Right; Grid.SetColumn(statusLabel, 1); labels.Children.Add(statusLabel);
        var top = Stack(composer, labels); Grid.SetRow(top, 1); panel.Children.Add(top);
        var listArea = new Grid(); listArea.Children.Add(queue); empty.Margin = new Thickness(24, 40, 24, 24); empty.IsHitTestVisible = false; listArea.Children.Add(empty);
        Grid.SetRow(listArea, 2); panel.Children.Add(listArea);
        var actions = Line(Button("Retry", () => SelectedAction("retry")), Button("Details", () => Exclusive(() => SelectedAction("metadata"))), Button("Remove", () => SelectedAction("remove")));
        detail.MaxLines = 3; detail.TextTrimming = TextTrimming.CharacterEllipsis;
        selectedDetails = Card(Stack(detail, actions)); selectedDetails.Visibility = Visibility.Collapsed; Grid.SetRow(selectedDetails, 3); panel.Children.Add(selectedDetails);
        return panel;
    }

    private UIElement SettingsPage()
    {
        foreach (var value in new[] { "copy", "ogg", "mp3", "opus", "aac", "vorbis" }) codec.Items.Add(value);
        foreach (var value in new[] { "auto", "normal", "high", "very_high" }) quality.Items.Add(value);
        output.TextChanged += (_, _) => { if (!loadingSettings) settingsDirty = true; };
        codec.SelectionChanged += (_, _) => { if (!loadingSettings) settingsDirty = true; };
        quality.SelectionChanged += (_, _) => { if (!loadingSettings) settingsDirty = true; };
        return new ScrollViewer { Content = Stack(Heading("Make it yours."), Label("Download preferences are shared with your existing Zotify app."),
            Card(Stack(output, Button("Choose folder.", ChooseFolderAsync), Line(codec, quality),
                Button("Save preferences", async () =>
                {
                    var result = await backend.RequestAsync("save", new() { ["settings"] = new JsonObject { ["output"] = output.Text.Trim(), ["format"] = codec.SelectedItem?.ToString() ?? "ogg", ["quality"] = quality.SelectedItem?.ToString() ?? "auto" } });
                    settingsDirty = false; ApplyStatus(result["data"]); Info("Preferences saved.");
                }, true))),
            Card(Stack(Label("Spotify account", 20), Label("Sign in through your browser. Connected status appears only after the backend verifies the session."),
                Line(Button("Connect Spotify", LoginAsync), Button("Verify session", () => Exclusive(async () => { await backend.RequestAsync("auth_check"); })), Button("Check components", () => Exclusive(async () => { await backend.RequestAsync("check"); Info("Component checks passed."); })))))) };
    }
    private UIElement ActivityPage() => Stack(Heading("Activity"), Label("Sanitized messages from the download engine."), activity,
        Button("Clear view", () => { activity.Text = ""; return Task.CompletedTask; }, operation: false));
    private UIElement SoulPage()
    {
        searchResults.Height = 230; transfers.Height = 190;
        return new ScrollViewer { Content = Stack(Heading("Find it on Soulseek."), soulState,
            Card(Stack(Line(soulUser, soulPassword), Line(Button("Connect", async () =>
            {
                var credentials = new JsonObject { ["username"] = soulUser.Text.Trim(), ["password"] = soulPassword.Password };
                soulPassword.Password = "";
                try { await backend.RequestAsync("soul_connect", credentials); } finally { credentials["password"] = null; }
            }, true), Button("Disconnect", async () => { await backend.RequestAsync("soul_disconnect"); })))),
            Card(Stack(Line(search, Button("Search", async () => { await backend.RequestAsync("soul_search", new() { ["query"] = search.Text.Trim() }); }, true),
                Button("Stop search", async () => { await backend.RequestAsync("soul_stop_search"); })), searchResults,
                Button("Download selected", () => SoulSelected("soul_download", searchResults, "result_id")))),
            Card(Stack(Label("Transfers", 20), transfers, Line(Button("Cancel transfer", () => SoulSelected("soul_cancel", transfers, "job_id")), Button("Retry transfer", () => SoulSelected("soul_retry", transfers, "job_id")))))) };
    }
    private Task SoulSelected(string action, ListView list, string key) =>
        list.SelectedItem is FrameworkElement row && row.Tag is string id ? backend.RequestAsync(action, new() { [key] = id }) : Task.CompletedTask;

    private async Task StartAsync()
    {
        try
        {
            SetBusy(true); backend.Start(AppContext.BaseDirectory);
            var response = await backend.RequestAsync("status"); ApplyStatus(response["data"]);
            ready = true;
            await SmokeReportAsync(response);
        }
        catch (Exception ex) { Error(ex.Message); await SmokeReportAsync(null); }
        finally { SetBusy(false); }
    }
    private async Task SmokeReportAsync(JsonObject? response)
    {
        var args = Environment.GetCommandLineArgs(); var index = Array.IndexOf(args, "--smoke-test");
        if (index < 0 || index + 1 >= args.Length) return;
        var data = response?["data"];
        var ok = response is not null && Flag(response, "ok") && Text(data, "ffmpeg").Length > 0 && Text(data, "ffprobe").Length > 0;
        File.WriteAllText(args[index + 1], new JsonObject { ["winui_window_created"] = true, ["backend_responded"] = response is not null, ["media_tools_found"] = ok }.ToJsonString());
        allowClose = true; await backend.DisposeAsync(); Environment.Exit(ok ? 0 : 1);
    }
    private void SetBusy(bool value)
    {
        busy = value;
        foreach (var button in operationButtons) button.IsEnabled = ready && !busy;
        stop.IsEnabled = ready && busy;
    }
    private async Task Exclusive(Func<Task> action)
    {
        if (busy) return;
        SetBusy(true);
        try { await action(); } finally { SetBusy(false); }
    }
    private Task LoginAsync() => Exclusive(async () =>
    {
        loginRequested = true;
        try { await backend.RequestAsync("login"); }
        finally { loginRequested = false; }
    });
    private Task RunQueueAsync() => Exclusive(async () =>
    {
        stopping = false;
        foreach (var id in jobs.Values.Where(j => Text(j, "state") == "queued").Select(j => Text(j, "id")).ToArray())
        {
            if (stopping) break;
            var result = await backend.RequestAsync("download", new() { ["job_id"] = id });
            // A failed download is a valid protocol result, never a completed download.
            var state = Text(result["job"], "state");
            if (state is "failed" or "partial") { Error(Text(result["job"], "error", "Some files could not be verified. Review this item before retrying.")); break; }
        }
    });
    private Task SelectedAction(string action) => queue.SelectedItem is JobRow row ? backend.RequestAsync(action, new() { ["job_id"] = row.Identifier }) : Task.CompletedTask;

    private async Task ChooseFolderAsync()
    {
        var picker = new FolderPicker(); picker.FileTypeFilter.Add("*");
        WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(this));
        var folder = await picker.PickSingleFolderAsync(); if (folder is not null) output.Text = folder.Path;
    }
    private Task OpenOutputAsync()
    {
        var path = output.Text;
        if (!Path.IsPathFullyQualified(path) || !Directory.Exists(path)) throw new IOException("The download folder does not exist yet. Choose it in Settings.");
        Process.Start(new ProcessStartInfo(path) { UseShellExecute = true }); return Task.CompletedTask;
    }
    private void Receive(JsonObject message)
    {
        switch (Text(message, "event"))
        {
            case "result":
                if (message["data"] is JsonObject data) ApplyStatus(data);
                break;
            case "job":
                if (message["job"] is JsonObject job) { jobs[Text(job, "id")] = (JsonObject)job.DeepClone(); RenderJobs(); }
                break;
            case "progress":
                if (jobs.TryGetValue(Text(message, "job_id"), out var current))
                {
                    foreach (var key in new[] { "percent", "overall_percent", "current_track", "detail", "state" })
                        if (message.ContainsKey(key)) current[key] = message[key]?.DeepClone();
                    if (rows.TryGetValue(Text(current, "id"), out var row)) row.Update(current);
                    RefreshDetail();
                }
                break;
            case "authentication": UpdateAuthentication(message["authentication"]); break;
            case "authorization":
                var address = Text(message, "url");
                if (loginRequested && ValidAuthorization(address))
                    try { Process.Start(new ProcessStartInfo(address) { UseShellExecute = true }); }
                    catch { Error("Could not open your browser. Check your default browser, then connect again."); }
                break;
            case "log":
                var text = activity.Text + Text(message, "text"); activity.Text = text.Length > 40000 ? text[^40000..] : text;
                break;
            case "soulseek": RenderSoul(message["data"]); break;
        }
    }
    private void ApplyStatus(JsonNode? data)
    {
        if (data is null) return;
        if (!settingsDirty && data["settings"] is JsonObject preferences)
        {
            loadingSettings = true;
            output.Text = Text(preferences, "output"); codec.SelectedItem = Text(preferences, "format", "ogg"); quality.SelectedItem = Text(preferences, "quality", "auto").Replace('-', '_');
            loadingSettings = false;
        }
        if (data["queue"] is JsonArray items)
        {
            jobs.Clear(); foreach (var job in items.OfType<JsonObject>()) jobs[Text(job, "id")] = (JsonObject)job.DeepClone(); RenderJobs();
        }
        if (data["authentication"] is not null) UpdateAuthentication(data["authentication"]);
        engine.Text = Text(data, "ffmpeg").Length > 0 && Text(data, "ffprobe").Length > 0 ? "Download engine ready    FFmpeg + FFprobe available" : "Media tools missing - check components in Settings";
    }
    private void UpdateAuthentication(JsonNode? auth)
    {
        connection.Text = Flag(auth, "verified") && Text(auth, "state") == "connected" ? "Connected � " + Text(auth, "username") : Text(auth, "state", "disconnected").Replace('_', ' ');
    }
    private void RenderJobs()
    {
        if (section is not ("queue" or "library")) return;
        var selected = (queue.SelectedItem as JobRow)?.Identifier;
        var visible = jobs.Values.Where(j => section != "library" || Text(j, "state") == "completed").ToArray();
        queue.Items.Clear(); rows.Clear();
        foreach (var job in visible)
        {
            var row = new JobRow(job); rows[row.Identifier] = row; queue.Items.Add(row);
            if (row.Identifier == selected) queue.SelectedItem = row;
        }
        empty.Visibility = visible.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        empty.Text = section == "library" ? "Your completed downloads will appear here." : "Your next favorite belongs here.\nPaste a Spotify link above to add it to your queue.";
        queueCount.Text = $"{visible.Length} items  �  {jobs.Values.Count(j => Text(j, "state") == "completed")} completed";
        RefreshDetail();
    }
    private void RefreshDetail()
    {
        if (selectedDetails is not null) selectedDetails.Visibility = queue.SelectedItem is JobRow ? Visibility.Visible : Visibility.Collapsed;
        if (queue.SelectedItem is JobRow row && jobs.TryGetValue(row.Identifier, out var job))
            detail.Text = string.Join("\n", new[] { Text(job, "current_track"), Text(job, "error"), Text(job, "metadata_error"), Text(job, "detail"), Text(job, "url") }.Where(s => s.Length > 0));
        else detail.Text = "Select a download to see details.";
    }
    private void RenderSoul(JsonNode? data)
    {
        if (data is null) return;
        soulState.Text = Text(data, "state") + " � " + Text(data, "search_state") + (Text(data, "error").Length > 0 ? "\n" + Text(data, "error") : "");
        soulActive = data["transfers"] is JsonArray current && current.OfType<JsonObject>().Any(j => Text(j, "state") is not ("completed" or "failed" or "cancelled"));
        ReplaceSoulList(searchResults, data["results"] as JsonArray, false);
        ReplaceSoulList(transfers, data["transfers"] as JsonArray, true);
    }
    private static void ReplaceSoulList(ListView list, JsonArray? items, bool transfer)
    {
        var selected = (list.SelectedItem as FrameworkElement)?.Tag as string; list.Items.Clear();
        if (items is null) return;
        foreach (var item in items.OfType<JsonObject>())
        {
            var title = Text(item, "title", Text(item, "filename"));
            var info = transfer ? Text(item, "state") + " � " + Text(item, "detail") : Text(item, "username") + " � " + Text(item, "format") + $" � {(Number(item, "size") ?? 0) / 1048576:0.0} MB";
            var content = Stack(Label(title, 14), Label(info, 12)); content.Spacing = 4; content.Tag = Text(item, "id"); content.Margin = new Thickness(4, 8, 4, 8);
            if (transfer) { var p = Progress(item); content.Children.Add(new ProgressBar { Minimum = 0, Maximum = 100, Value = p ?? 0, IsIndeterminate = p is null && IsActive(item), Height = 3 }); }
            list.Items.Add(content); if ((string)content.Tag == selected) list.SelectedItem = content;
        }
    }
    private void Error(string message) { notice.Title = "Something needs attention"; notice.Message = message; notice.Severity = InfoBarSeverity.Error; notice.IsOpen = true; }
    private void Info(string message) { notice.Title = message; notice.Message = ""; notice.Severity = InfoBarSeverity.Success; notice.IsOpen = true; }
    private async void OnClosing(AppWindow sender, AppWindowClosingEventArgs args)
    {
        if (allowClose) return;
        args.Cancel = true;
        if (cdBusy) { Error("A CD operation is active. Stop it from Burn audio CD and wait for the drive to finish before closing."); return; }
        if (closingPrompt) return;
        if (busy || jobs.Values.Any(IsActive) || soulActive)
        {
            closingPrompt = true;
            var dialog = new ContentDialog { XamlRoot = root.XamlRoot, Title = "Close Zotify?", Content = "Active downloads and Soulseek transfers will stop. Your queue and verified files will be kept.", PrimaryButtonText = "Stop and close", CloseButtonText = "Keep open", DefaultButton = ContentDialogButton.Close };
            ContentDialogResult answer;
            try { answer = await dialog.ShowAsync(); } finally { closingPrompt = false; }
            if (answer != ContentDialogResult.Primary) return;
        }
        stopping = true; allowClose = true; await backend.DisposeAsync(); Close();
    }

    private sealed class JobRow : Grid
    {
        public string Identifier { get; }
        private readonly Image art = new() { Width = 44, Height = 44, Stretch = Stretch.UniformToFill };
        private readonly TextBlock title = new() { FontFamily = new FontFamily("Segoe UI Variable Text"), FontSize = 14, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
        private readonly TextBlock subtitle = Label("", 12);
        private readonly TextBlock state = Label("", 12);
        private readonly Border stateBadge = new() { CornerRadius = new CornerRadius(5), Padding = new Thickness(9, 5, 9, 5), HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center };
        private readonly ProgressBar progress = new() { Minimum = 0, Maximum = 100, Height = 3, Foreground = Accent };
        private string? artUrl;
        public JobRow(JsonObject job)
        {
            Identifier = Text(job, "id"); ColumnSpacing = 14; Padding = new Thickness(12, 10, 12, 10);
            ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(44) });
            ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(125) });
            var placeholder = new Grid(); placeholder.Children.Add(new FontIcon { Glyph = "\uE8D6", Foreground = Muted }); placeholder.Children.Add(art);
            Children.Add(new Border { Child = placeholder, Background = Surface, CornerRadius = new CornerRadius(5), Height = 44 });
            var labels = Stack(title, subtitle, progress); labels.Spacing = 5; Grid.SetColumn(labels, 1); Children.Add(labels);
            state.TextAlignment = TextAlignment.Center; state.FontSize = 11; state.FontWeight = Microsoft.UI.Text.FontWeights.SemiBold;
            stateBadge.Child = state; Grid.SetColumn(stateBadge, 2); Children.Add(stateBadge);
            Update(job);
        }
        public void Update(JsonObject job)
        {
            title.Text = Text(job, "title"); if (title.Text.Length == 0) title.Text = "Spotify " + Text(job, "item_type", "item");
            subtitle.Text = string.Join(" � ", new[] { Text(job, "artist"), Text(job, "item_type"), Number(job, "track_count") is { } count ? $"{count:0} tracks" : "" }.Where(s => s.Length > 0));
            var status = Text(job, "state", "queued"); var p = Progress(job);
            var caption = status.Replace('_', ' ');
            state.Text = (caption.Length > 0 ? char.ToUpperInvariant(caption[0]) + caption[1..] : "Queued") + (p is not null && IsActive(job) ? $"  {p:0}%" : "");
            var color = status == "completed" ? Color.FromArgb(255, 77, 219, 131)
                : status is "failed" or "partial" ? Color.FromArgb(255, 255, 133, 130)
                : IsActive(job) ? Color.FromArgb(255, 105, 217, 153) : Color.FromArgb(255, 172, 182, 176);
            state.Foreground = new SolidColorBrush(color);
            stateBadge.Background = new SolidColorBrush(Color.FromArgb(24, color.R, color.G, color.B));
            ToolTipService.SetToolTip(title, title.Text);
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(this, title.Text + ", " + state.Text);
            progress.IsIndeterminate = p is null && IsActive(job); progress.Value = p ?? 0;
            progress.Visibility = IsActive(job) ? Visibility.Visible : Visibility.Collapsed;
            var address = Text(job, "artwork_url");
            if (address != artUrl)
            {
                artUrl = address; art.Source = null;
                if (Uri.TryCreate(address, UriKind.Absolute, out var u) && u.Scheme == "https" && new[] { "i.scdn.co", "image-cdn-ak.spotifycdn.com", "image-cdn-fa.spotifycdn.com" }.Contains(u.Host)) art.Source = new BitmapImage(u);
            }
        }
    }
}

