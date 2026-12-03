namespace SolidworksExecution.Models
{
    public class ToolRequest
    {
        public string OperationId { get; set; }
        public string Tool { get; set; }
        public int StateVersion { get; set; }
        public object Params { get; set; }

        // Opt-in profiling: return the call's phase spans in the response (`profile`).
        public bool Profile { get; set; }

        // The adapter's read-only path fragments (';'-separated, `readOnlyPaths`): the save guard
        // refuses them too, also when this server's own environment lacks them.
        public string ReadOnlyPaths { get; set; }
    }
}
