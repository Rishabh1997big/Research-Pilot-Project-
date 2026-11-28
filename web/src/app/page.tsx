import Conversation from "@/components/landing/Conversation";
import FinalCall from "@/components/landing/FinalCall";
import Hero from "@/components/landing/Hero";
import Nav from "@/components/landing/Nav";
import Numbers from "@/components/landing/Numbers";
import ReportGallery from "@/components/landing/ReportGallery";
import ScrollWorld from "@/components/landing/ScrollWorld";
import Cursor from "@/components/motion/Cursor";
import Loader from "@/components/motion/Loader";
import SmoothScroll from "@/components/motion/SmoothScroll";

export default function Home() {
  return (
    <>
      <Loader />
      <SmoothScroll />
      <Cursor />
      <Nav />
      <main>
        <Hero />
        <ScrollWorld />
        <ReportGallery />
        <Numbers />
        <Conversation />
        <FinalCall />
      </main>
    </>
  );
}
