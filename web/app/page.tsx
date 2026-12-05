import Chat from "@/components/Chat";

// Shell shows sign-in instead of this page when signed out, so skip Next's instant-navigation check.
export const instant = false;

export default function ChatPage() {
  return <Chat />;
}
