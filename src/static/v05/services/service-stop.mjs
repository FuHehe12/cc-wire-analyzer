// feature_ids: APP-03, CON-05, NFR-07
export async function stopService({readRuntime,review,write}) {
  const runtime=await readRuntime();
  if(!await review(runtime))return null;
  // The service, not the window's possibly incomplete job list, proves idleness.
  return write('ui.service.stop',{expected_runtime_revision:runtime.runtime_revision});
}
